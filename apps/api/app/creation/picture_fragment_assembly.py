"""Finite, durable H264 picture windows with the original approved burn-in layers."""
from dataclasses import asdict, replace
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
import stat

from app.canvas import canvas_size
from app.creation.assembly_manifest import PictureAssemblyWindow, iter_picture_windows
from app.creation.contracts import ArtifactRecord, DependencyEdge, TaskEvent, TransformRun
from app.creation.picture_fragment_layers import PictureFrameLayer, picture_captions, picture_fragment_recipe, picture_window_layers
from app.creation.picture_leaf_reuse import (file_identity as _identity, layered_revisions, picture_basis,
                                             picture_history, picture_leaf_reader)
from app.creation.source_task_use_case import resolve_adopted_manual_source
from app.creation.staged_publication import StagedPublication
from app.packet_copy_policy import packet_publication_mode
from app.graphic_overlays import validate_overlays
from app.graphic_sources import graphic_source_facts
from app.models import utc_now
from app.montage import creation_task_montage_plan_from_payload, render_granted_picture_fragment
from app.subtitle_schedule import TimedCaption, subtitle_schedule, schedule_srt
from app.task_audio import media_digest
from app.creation.render_generation import current_render_generation, latest_adopted_render, render_namespace, render_generation_fields, stored_render_scope


def _window_load(window, sources, images, layers):
    clips = window.clips
    if window.layered:
        # Duration caps the longest decoder and the output clock. Every simultaneous
        # input is charged separately, even if two layers read the same file.
        durations = [float(item['duration']) for item in window.composition['inputs'] if item is not None]
        seconds = max(window.frame_count / 30, *durations)
    else:
        clip = window.input_clip()
        seconds = round(clip.source_end_seconds - clip.source_start_seconds, 10) if clip else window.frame_count / 30
    input_bytes = sum(sources[item.source_path]['file_identity']['size_bytes'] for item in clips if item)
    return dict(decode_seconds=seconds, input_bytes=input_bytes + sum(item['size_bytes'] for item in images.values()),
                overlay_count=len(layers) + len(clips) - 1)


def _sealed_threads(basis):
    threads = basis.get('threads') if isinstance(basis, dict) else None
    if type(threads) is not int or threads <= 0:
        raise ValueError('原画面窗口的封存线程数无效')
    return threads


def _require_current_files(manifest):
    # A SQLite transaction cannot freeze files while completed fragments are read.
    for source in manifest['sources'].values():
        if _identity(source['path']) != source['file_identity']:
            raise ValueError('画面来源在封存期间已变化')
    for image in manifest['images'].values():
        if any(image[key] != value for key, value in _identity(image['path']).items()):
            raise ValueError('画面图片在封存期间已变化')


class PictureFragmentAssembly:
    def __init__(self, repository, artifact_store, temporary_root, *, metadata, picture_renderer,
                 render_budget, packet_copy_assembly):
        self.repository, self.store = repository, artifact_store
        self.metadata, self.renderer = metadata, picture_renderer
        self.budget, self.packet = render_budget, packet_copy_assembly
        self.root = Path(temporary_root).expanduser().resolve() / 'picture-fragments'

    def manifest_id(self, job, *, connection=None):
        return render_namespace(f'event_{job.id}_picture_fragment_manifest',
            current_render_generation(self.repository, job, connection=connection))

    def _inputs(self, job, actor, *, connection=None):
        from app.source_policy import knowledge_item_readable as content_readable
        task = self.repository.task_records.get_creation_task(job.workspace_id, job.task_id, connection=connection)
        if (actor.workspace_id != job.workspace_id or task.owner_user_id != (actor.user_id or actor.member_id)
                or not content_readable(user_id=actor.user_id or actor.member_id, local_diagnostic=False,
                    visibility=task.visibility, owner_user_id=task.owner_user_id)):
            raise PermissionError('画面窗口不属于原任务成员')
        montage = creation_task_montage_plan_from_payload(self.repository.get_creation_task_montage_plan(
            job.workspace_id, job.task_id, connection=connection))
        if any(clip.person_render_id for clip in montage.clips):
            raise ValueError('人物片段尚未接入此硬切窗口生产路径')
        plan = (self.repository.plan_records.get_creation_plan(job.workspace_id, task.plan_id) if connection is None
            else self.repository.plan_records.read_creation_plan(connection, job.workspace_id, task.plan_id))
        manual_source = resolve_adopted_manual_source(self.repository, task, plan, actor, connection=connection)
        options = {'manual_source': manual_source} if manual_source is not None else {}
        files, _graphics = self.renderer.qualified_picture_sources(job.workspace_id, task, montage, [montage], actor,
            connection=connection, **options)
        current_version = self.repository.timeline_records.get_timeline_version(job.workspace_id,
            task.current_timeline_version_id, connection=connection) if task.current_timeline_version_id else None
        tracks, captions = picture_captions(self.metadata, task, current_version, montage, connection=connection)
        graphics = [item.model_dump() for item in validate_overlays(montage.graphic_overlays, montage.duration_seconds)]
        image_facts = {}
        for graphic in graphics:
            if graphic['kind'] == 'image':
                original = graphic['source_ref']
                facts = graphic_source_facts(self.repository, self.store, job.workspace_id, job.task_id, original,
                    actor=actor, connection=connection)
                image_facts[original] = facts
                graphic['source_ref'] = facts['path']
        sources = {}
        for clip in montage.clips:
            adopted = manual_source is not None and manual_source.video(clip) is not None
            # Every asset/reference pair was qualified above. Registration belongs to the reference.
            if connection is not None and connection.in_transaction and clip.source_path in sources:
                continue
            path = self.repository.resolve_workspace_media_reference(job.workspace_id, clip.source_path,
                require_registered=True, connection=connection)
            sources[clip.source_path] = {'path': str(path), 'file_identity': _identity(path)}
            if adopted:
                sources[clip.source_path]['manual_window'] = manual_source.window_binding()
        for ref, revisions in layered_revisions(self.repository, montage, connection=connection).items():
            sources[ref]['revision_digest'] = media_digest(revisions)
        sidecar = (subtitle_schedule([replace(track, style={**track.style, 'enabled': True}) for track in tracks],
            montage.duration_seconds) if tracks is not None else captions)
        return task, montage, captions, graphics, sources, image_facts, files, schedule_srt(sidecar)

    def prepare(self, job, *, actor, write_guard, connection=None, independent_sidecar=False):
        if connection is None:
            with self.repository._connect() as conn:
                conn.execute('BEGIN IMMEDIATE')
                return self.prepare(job, actor=actor, write_guard=write_guard, connection=conn,
                    independent_sidecar=independent_sidecar)
        existing = self.manifest(job, actor=actor, connection=connection)
        if existing is not None:
            return existing
        if self.budget is None:
            raise ValueError('画面窗口缺少本机CPU编码预算')
        scope = render_generation_fields(current_render_generation(self.repository, job, connection=connection))
        task, montage, captions, graphics, sources, images, files, subtitle_text = self._inputs(job, actor, connection=connection)
        width, height = canvas_size(montage.aspect_ratio)
        if not self.budget.allows_picture_size(width, height):
            raise ValueError(f'当前设备准备覆盖 {self.budget.max_width_px}×{self.budget.max_height_px}，'
                f'成片需要 {width}×{height}；请在设备设置按所需尺寸完成准备后继续。')
        max_seconds = min(self.budget.max_duration_seconds, self.budget.max_pixel_seconds/(width*height))
        max_frames = int(Fraction(str(max_seconds))*30)
        if max_frames <= 0:
            raise ValueError('当前CPU编码档不能容纳一帧目标画幅')
        units = []
        required_overlay_count = 0
        previous = self._previous(job, connection=connection) if independent_sidecar and scope else None
        read_leaf = picture_leaf_reader(self.repository, self.store, job, connection=connection)
        previous_units = {unit['recipe']['digest']: unit for unit in previous[1]['units']} if previous else {}
        picture_recipe = self.packet.recipe(job, connection=connection)
        for window in iter_picture_windows(montage, source_identities=sources, max_frames_per_unit=max_frames,
                                           seek_to_window=independent_sidecar):
            layers = picture_window_layers(window, captions=captions, graphic_overlays=graphics)
            recipe = picture_fragment_recipe(window, layers)
            identity = media_digest({'workspace_id': job.workspace_id, 'task_id': job.task_id,
                'job_id': job.id, 'recipe': recipe, 'picture_recipe': picture_recipe})
            clip = None if window.layered else window.clip
            source = sources[clip.source_path] if clip is not None else None
            graphics_count = sum(layer.kind == 'graphic' for layer in layers)
            caption_count = sum(layer.kind == 'subtitle' for layer in layers)
            load = _window_load(window, sources, images, layers)
            clip_count = len(window.clips)
            decode_seconds, input_bytes = load['decode_seconds'], load['input_bytes']
            template_count = sum(layer.kind == 'graphic' and layer.value.get('kind') == 'template' for layer in layers)
            if template_count > self.budget.max_template_count:
                raise ValueError(f'当前单元含 {template_count} 个HTML动画图层；请按真实动画图层数准备媒体能力')
            required_overlay_count = max(required_overlay_count, load['overlay_count'])
            if (decode_seconds > max_seconds or input_bytes > self.budget.max_input_bytes
                    or clip_count > self.budget.max_clip_count):
                if window.layered:
                    raise ValueError(f'这段画面需要同时处理 {clip_count} 个镜头，超出当前设备能力。请缩短素材或减少叠层后再试。')
                raise ValueError(f'当前画面单元需解码 {decode_seconds:g} 秒（准备覆盖 {max_seconds:g} 秒），'
                    f'输入 {input_bytes} 字节（覆盖 {self.budget.max_input_bytes}），'
                    f'1 个镜头（覆盖 {self.budget.max_clip_count}）。'
                    '请回读当前设备能力，按真实解码范围和输入形状完成CPU媒体准备并核验结果后，沿原Job继续；'
                    '不能靠再切小输出窗口缩报解码前缀，也不提高资源阈值。')
            unit = {'id': identity, 'artifact_id': f'artifact_picture_fragment_{identity}',
                'window': asdict(window), 'layers': [asdict(layer) for layer in layers], 'recipe': recipe,
                'source': source, **load, 'template_count': template_count, 'graphics': graphics_count, 'captions': caption_count}
            if independent_sidecar and clip is not None:
                unit['source_ref'] = window.clip.source_path
                unit['reuse_basis'] = self._basis(job, window, layers, recipe, source=source, connection=connection)
            if unit.get('reuse_basis') is not None and (old := previous_units.get(recipe['digest'])) is not None:
                candidate = old.get('reuse') or {'origin_version_id': previous[0], 'unit_id': old['id'],
                    'artifact_id': old['artifact_id']}
                try:
                    reference, _ = read_leaf(candidate, unit['reuse_basis'], source,
                        selecting=old.get('reuse') is None)
                    if 'manual_window' in source and reference['source_sha256'] != source['manual_window']['sha256']:
                        raise ValueError('历史叶片未使用本次采用的原片内容')
                except (KeyError, ValueError, FileNotFoundError):
                    pass  # No frozen binding yet: the current window can be produced normally.
                else:
                    unit['reuse'] = reference
            units.append(unit)
        if not units:
            raise ValueError('画面窗口没有完整输出单元')
        if required_overlay_count > self.budget.max_overlay_count:
            from app.creation_execution import PictureLayerPreparationRequired

            write_guard(connection)
            raise PictureLayerPreparationRequired(task.current_timeline_version_id, required_overlay_count)
        sidecar_bytes = len(subtitle_text.encode('utf-8'))
        if sidecar_bytes >= self.budget.max_output_bytes:
            raise ValueError('原字幕sidecar单元超过本次总发布分配，不能抬高作品或单元上限')
        subtitle_sha = hashlib.sha256(subtitle_text.encode('utf-8')).hexdigest()
        sidecar = {'sha256': subtitle_sha, 'size_bytes': sidecar_bytes,
            'id': media_digest([job.workspace_id, job.task_id, job.id, task.current_timeline_version_id,
                scope, subtitle_sha, 'subtitle-sidecar/v2'])}
        subtitle_unit = units[-1]
        if independent_sidecar and sidecar_bytes:
            subtitle_unit = next((unit for unit in reversed(units) if 'reuse' not in unit), subtitle_unit)
            subtitle_unit.pop('reuse', None)
        subtitle_unit.update(subtitle_bytes=sidecar_bytes, subtitle_sha256=subtitle_sha)
        subtitle_unit['id'] = media_digest([subtitle_unit['id'], subtitle_sha, 'subtitle-sidecar/v1'])
        subtitle_unit['artifact_id'] = f'artifact_picture_fragment_{subtitle_unit["id"]}'
        if independent_sidecar:
            # Charge the small text write to a picture unit. Its media
            # grant already covers the file, so no additional queue is needed.
            sidecar['embedded_unit_id'] = subtitle_unit['id']
        payload = {'version': 'picture-fragment-assembly/v3' if independent_sidecar else 'picture-fragment-assembly/v2',
            **scope, 'subtitle_text': subtitle_text, 'job_id': job.id, 'input_digest': job.input_digest,
            'task_id': task.id, 'head': task.current_timeline_version_id, 'subtitles': [asdict(cue) for cue in captions],
            'picture_recipe': picture_recipe, 'sources': sources, 'images': images,
            'qualified_files': files, 'units': units}
        if any('video_refs' in unit['recipe'] for unit in units):
            payload['layered_frame_limit'] = max_frames
        if independent_sidecar:
            payload['sidecar'] = sidecar
        payload = json.loads(json.dumps(payload, default=str))
        payload['digest'] = media_digest(payload)
        write_guard(connection)
        from app.creation_execution import CreationExecutionActor
        event = self.repository.execution_records.get_task_event(job.workspace_id, f'event_{job.id}_start', connection=connection)
        if actor != CreationExecutionActor.from_event(job.workspace_id, event.payload):
            raise PermissionError('画面窗口原Job身份不匹配')
        _require_current_files(payload)
        current = self.repository.task_records.get_creation_task(job.workspace_id, job.task_id, connection=connection)
        if (current.current_timeline_version_id != payload['head']
                or self.packet.recipe(job, connection=connection) != payload['picture_recipe']):
            raise ValueError('原任务画面配方在manifest封存期间已变化')
        self.repository.execution_records.append_task_event(TaskEvent(self.manifest_id(job, connection=connection),
            job.workspace_id, job.task_id, job.id, 'picture_fragment_manifest', payload), connection=connection)
        # Select only from the persisted evidence, including on first creation.
        sealed = self.manifest(job, actor=actor, connection=connection)
        if sealed is None:
            raise ValueError('画面窗口清单写入后无法回读')
        return sealed

    def _previous(self, job, *, connection):
        try:
            previous = latest_adopted_render(self.repository, job, connection=connection)
            if previous is not None:
                manifest = picture_history(self.repository, job, previous, connection=connection)
                if manifest is not None:
                    return previous[0].id, manifest
        except (KeyError, ValueError, FileNotFoundError):
            pass  # Missing or incompatible old proof is not a reusable input.
        return None

    def _basis(self, job, window, layers, recipe, *, connection, source=None, threads=None):
        clip = window.clip
        # Only optional evidence for registered library media. Presenter and
        # derived sources keep their own production/authorization paths.
        if clip.person_render_id or clip.asset_id.startswith('person:') or not clip.source_path.startswith('workspace://'):
            return None
        try:
            asset = self.repository.get_asset(job.workspace_id, clip.asset_id, connection=connection)
        except KeyError:
            return None
        basis = picture_basis(window, layers, recipe, asset,
            threads=self.budget.max_threads if threads is None else threads,
            backend_identity=self.packet.budget.backend_identity if self.packet.budget is not None else None)
        if basis is not None and source is not None and 'manual_window' in source:
            basis['manual_window'] = source['manual_window']
        return basis

    @staticmethod
    def _window_and_layers(unit):
        return PictureAssemblyWindow(**unit['window']), [
            PictureFrameLayer(item['kind'], TimedCaption(**item['value']) if item['kind'] == 'subtitle' else item['value'],
                item['first_frame'], item['last_frame']) for item in unit['layers']]

    def manifest(self, job, *, actor, connection=None):
        if connection is None:
            with self.repository.execution_inputs.creation_execution_read() as conn:
                return self.manifest(job, actor=actor, connection=conn)
        try:
            event = self.repository.execution_records.get_task_event(job.workspace_id, self.manifest_id(job, connection=connection), connection=connection)
        except KeyError:
            return None
        payload = event.payload
        task, montage, captions, graphics, sources, images, files, subtitle_text = self._inputs(job, actor, connection=connection)
        if (stored_render_scope(payload) != (render_generation_fields(current_render_generation(self.repository, job, connection=connection)) or None)
                or payload['digest'] != media_digest({key: value for key, value in payload.items() if key != 'digest'})
                or payload['job_id'] != job.id or payload['task_id'] != job.task_id or payload['input_digest'] != job.input_digest
                or payload['head'] != task.current_timeline_version_id or payload['sources'] != sources
                or payload['images'] != images or payload['qualified_files'] != json.loads(json.dumps(files))
                or payload['subtitles'] != [asdict(cue) for cue in captions]
                or payload.get('subtitle_text', subtitle_text) != subtitle_text
                or payload['picture_recipe'] != self.packet.recipe(job, connection=connection)):
            raise ValueError('原画面窗口身份、授权来源或实际字幕已变化')
        if any('revision_digest' in source for source in sources.values()):
            # Rebuild with the original split limit. A later device profile must
            # neither change the cut points nor legitimize an old single-input unit.
            expected = iter_picture_windows(montage, source_identities=sources,
                max_frames_per_unit=payload.get('layered_frame_limit'), seek_to_window='sidecar' in payload)
            for unit, window in zip(payload['units'], expected, strict=True):
                if unit['window'] != asdict(window):
                    raise ValueError('分段画面与当前剪辑不一致，请重新制作。')
                if window.layered:
                    layers = picture_window_layers(window, captions=captions, graphic_overlays=graphics)
                    if (unit.get('reuse') is not None or unit.get('reuse_basis') is not None
                            or unit['recipe'] != picture_fragment_recipe(window, layers)
                            or any(unit[key] != value for key, value in _window_load(window, sources, images, layers).items())):
                        raise ValueError('叠层画面或制作范围已变化，请重新制作。')
        manual = any('manual_window' in source for source in sources.values())
        read_leaf = picture_leaf_reader(self.repository, self.store, job, connection=connection)
        for unit in payload['units']:
            if manual and 'video_refs' not in unit['recipe']:
                clip = PictureAssemblyWindow(**unit['window']).clip
                if clip is None:
                    if unit['source'] is not None:
                        raise ValueError('黑底窗口带有未知来源')
                elif clip not in montage.clips or unit['source'] != sources[clip.source_path]:
                    raise ValueError('画面窗口超出原采用范围或来源已变化')
            if unit.get('reuse') is not None:
                self._reused(job, unit, read_leaf, connection=connection)
        return payload

    def next_unit(self, job, *, actor, request=None, connection=None, write_guard=None, sidecars=None):
        """Qualify one picture snapshot per decision, never across submissions or grants."""
        if write_guard is not None:
            if connection is None or not connection.in_transaction:
                raise ValueError('准备画面与拼接必须复用当前写事务')
            manifest = self.prepare(job, actor=actor, write_guard=write_guard, connection=connection,
                independent_sidecar=sidecars is not None)
        elif connection is None:
            with self.repository.execution_inputs.creation_execution_read() as conn:
                return self.next_unit(job, actor=actor, request=request, connection=conn, sidecars=sidecars)
        else:
            manifest = self.manifest(job, actor=actor, connection=connection)
        pending = self._next_from_manifest(job, manifest, request=request, connection=connection)
        if pending is None and sidecars is not None:
            pending = sidecars.next_unit(job, manifest, request=request, connection=connection,
                render_output_limit=self.budget.max_output_bytes)
        if pending is None and write_guard is not None and self.packet.manifest(job, connection=connection) is None:
            def packet_guard(conn):
                write_guard(conn)
                _require_current_files(manifest)

            self.packet.prepare(job, self._artifact_ids(manifest), actor=actor, write_guard=packet_guard,
                connection=connection, reused_leaves=self._packet_bindings(manifest))
        return pending

    def _next_from_manifest(self, job, manifest, *, request=None, connection):
        """Select from the manifest already verified on this connection."""
        if manifest is None:
            return None
        for unit in manifest['units']:
            if unit.get('reuse') is not None:
                continue
            current = request is not None and request.resources.get('picture_fragment_unit') == unit['id'] and request.state in {'granted', 'yield_requested'}
            if not current:
                try:
                    self.packet._parent(job, unit['artifact_id'], manifest['picture_recipe'], connection=connection)
                except KeyError:
                    pass
                else:
                    continue
            window = PictureAssemblyWindow(**unit['window'])
            width, height = canvas_size(window.aspect_ratio)
            key = f'render:picture-fragment:v1:{unit["id"]}'
            # Only the digested manifest can independently prove the encoder's
            # original thread count. Admission checks it against today's cap.
            basis = unit.get('reuse_basis')
            threads = self.budget.max_threads if basis is None else _sealed_threads(basis)
            output_limit = self.budget.max_output_bytes
            temporary_limit = self.budget.additional_disk_bytes
            timeout = self.budget.max_timeout_seconds
            if (request is not None and request.unit_key == key
                    and request.resources.get('picture_fragment_unit') == unit['id']):
                # The queue owns the original ceilings. Admission still checks them
                # against today's profile; rebuild everything that identifies the input.
                output_limit = request.resources.get('max_output_bytes')
                temporary_limit = request.resources.get('picture_temporary_limit_bytes')
                timeout = request.resources.get('timeout_seconds')
                if (type(output_limit) is not int or output_limit <= unit.get('subtitle_bytes', 0)
                        or type(temporary_limit) is not int or temporary_limit <= 0
                        or type(timeout) not in {int, float} or timeout <= 0 or not math.isfinite(timeout)):
                    raise ValueError('原画面窗口的输出、暂存或时限额度无效')
                if (type(request.resources.get('threads')) is not int
                        or type(request.resources.get('picture_generated_bytes_limit')) is not int
                        or ('subtitle_bytes' in unit and type(request.resources.get('picture_video_output_bytes')) is not int)):
                    raise ValueError('原画面窗口的线程或派生额度无效')
            resources = {'kind': 'creation_render', 'execution_mode': 'cpu_ffmpeg', 'picture_fragment_unit': unit['id'],
                **(stored_render_scope(manifest) or {}),
                'picture_recipe_digest': manifest['picture_recipe'], 'picture_fragment_recipe': unit['recipe'],
                'picture_fragment': {'first_frame': window.timeline_start_frame,
                    'packet_count': window.frame_count, 'contract': 'h264-crf20-b0-fmp4/v1'},
                'duration_seconds': unit['decode_seconds'], 'width_px': width, 'height_px': height,
                'input_bytes': unit['input_bytes'], 'clip_count': len(window.clips), 'overlay_count': unit['overlay_count'],
                'template_count': unit.get('template_count', 0),
                'max_output_bytes': output_limit, 'threads': threads,
                'timeout_seconds': timeout,
                'picture_fragment_manifest_digest': manifest['digest'],
                'picture_temporary_limit_bytes': temporary_limit,
                'picture_generated_bytes_limit': 2*output_limit+temporary_limit}
            if 'subtitle_bytes' in unit:
                resources['subtitle_sidecar_bytes'] = unit['subtitle_bytes']
                resources['subtitle_sidecar_sha256'] = unit['subtitle_sha256']
                resources['picture_video_output_bytes'] = output_limit - unit['subtitle_bytes']
            return key, resources
        return None

    def _reused(self, job, unit, read_leaf, *, connection):
        window, layers = self._window_and_layers(unit)
        source = unit['source']
        sealed_basis = unit['reuse_basis']
        basis = self._basis(job, window, layers, unit['recipe'], source=source,
            threads=_sealed_threads(sealed_basis), connection=connection)
        if (basis != sealed_basis or ('manual_window' in source
                and unit['reuse']['source_sha256'] != source['manual_window']['sha256'])):
            raise ValueError('已封存复用叶片的当前源版本或渲染条件已变化')
        read_leaf(unit['reuse'], basis, source)

    @staticmethod
    def _artifact_ids(manifest):
        return [unit['reuse']['artifact_id'] if unit.get('reuse') is not None else unit['artifact_id']
            for unit in manifest['units']]

    @staticmethod
    def _packet_bindings(manifest):
        return {unit['reuse']['artifact_id']: {'reference': unit['reuse'], 'basis': unit['reuse_basis'],
            'source': unit['source']} for unit in manifest['units'] if unit.get('reuse') is not None}

    def _layout(self, job, unit):
        directory = self.root/job.workspace_id/job.task_id/job.id/unit['id']
        logical = f'workspaces/{job.workspace_id}/tasks/{job.task_id}/picture-fragments/{job.id}/{unit["id"]}.mp4'
        return logical, directory, self.store._target(logical).with_suffix('.copying')

    @staticmethod
    def _attempt_directory(directory, generation):
        return directory.with_name(f'{directory.name}.grant-{generation}')

    def _quit_retry_directory(self, conn, job, grant, directory, publication_paths):
        if any(os.path.lexists(path) for path in publication_paths):
            return None
        # Only the first attempt that entered the writer owns the unqualified path.
        # Never infer ownership from the existence or length of another generation's file.
        previous = conn.execute(
            "SELECT json_extract(payload_json, '$.permit_generation') AS generation FROM task_events "
            "WHERE workspace_id=? AND task_id=? AND job_id=? AND event_type='task_execution_unit_started' "
            "AND json_extract(payload_json, '$.request_id')=? AND json_extract(payload_json, '$.unit_key')=? "
            "AND json_type(payload_json, '$.permit_generation')='integer' AND generation<? "
            "ORDER BY generation",
            (job.workspace_id, job.task_id, job.id, grant.request_id, grant.unit_key, grant.generation),
        )
        has_base = False
        for row in previous:
            generation = row['generation']
            settled = self._quit_settlement(conn, job, grant, generation)
            if settled is None:
                return None
            attempt = self._attempt_directory(directory, generation)
            try:
                measured = self.repository.execution_records.get_task_event(job.workspace_id,
                    f'event_{grant.request_id}_{generation}_picture_fragment_output', connection=conn)
            except KeyError:
                if (settled['usage_source'] != 'picture_fragment_preflight_no_output'
                        or settled['output_bytes'] != 0 or os.path.lexists(attempt)):
                    return None
                continue
            if (settled['usage_source'] != 'picture_fragment_worker_output_measurement'
                    or measured.event_type != 'picture_fragment_output_measured'
                    or (measured.task_id, measured.job_id) != (job.task_id, job.id)
                    or measured.payload.get('request_id') != grant.request_id
                    or measured.payload.get('permit_generation') != generation
                    or measured.payload.get('consumption_known') is not True
                    or type(measured.payload.get('output_bytes')) is not int
                    or measured.payload['output_bytes'] != settled['output_bytes']
                    or not self._matches_partial(attempt if has_base else directory, settled['output_bytes'])):
                return None
            has_base = True
        return self._attempt_directory(directory, grant.generation) if has_base else None

    def _quit_settlement(self, conn, job, grant, generation):
        lookup = self.repository.execution_records.get_task_event
        try:
            interrupted = lookup(job.workspace_id, f'event_{job.id}_permission_{generation}', connection=conn)
            settled = lookup(job.workspace_id, f'event_{job.id}_picture_fragment_usage_{generation}', connection=conn)
        except KeyError:
            return None
        if (any((event.task_id, event.job_id) != (job.task_id, job.id)
                or event.payload.get('request_id') != grant.request_id
                or event.payload.get('permit_generation') != generation for event in (interrupted, settled))
                or interrupted.event_type != 'creation_execution_stage'
                or (interrupted.payload.get('stage'), interrupted.payload.get('status'),
                    interrupted.payload.get('reason')) != ('render', 'interrupted', 'application_quit')
                or interrupted.payload.get('permit_retained') is not False
                or settled.event_type != 'task_execution_unit_settled'
                or settled.payload.get('usage_id') != f'{grant.request_id}:{generation}'
                or settled.payload.get('unit_key') != grant.unit_key
                or type(settled.payload.get('output_bytes')) is not int
                or not settled.payload.get('usage_source')):
            return None
        return settled.payload

    @staticmethod
    def _matches_partial(directory, expected):
        try:
            if not stat.S_ISDIR(directory.lstat().st_mode):
                return False
            files = list(directory.iterdir())
            if not files:
                return expected == 0
            return (len(files) == 1 and files[0].name == 'picture.mp4'
                    and _identity(files[0])['size_bytes'] == expected)
        except (OSError, ValueError):
            return False

    def has_no_interrupted_output(self, job, actor, started_event, *, connection=None):
        """Check the full publication footprint without recording a settlement."""
        payload = started_event.payload
        unit_key = payload.get('unit_key')
        if not isinstance(unit_key, str) or not unit_key.startswith('render:picture-fragment:v1:'):
            return False
        request_id = payload.get('request_id')
        generation = payload.get('permit_generation')
        if (not isinstance(request_id, str) or not request_id
                or isinstance(generation, bool) or not isinstance(generation, int) or generation < 0):
            return False
        manifest = self.manifest(job, actor=actor, connection=connection)
        unit_id = unit_key.rsplit(':', 1)[-1]
        unit = next((item for item in manifest['units'] if item['id'] == unit_id), None)
        if unit is None:
            return False
        logical, directory, publication_file = self._layout(job, unit)
        paths = [directory, self._attempt_directory(directory, generation),
                 publication_file, self.store._target(logical)]
        if unit.get('subtitle_bytes', 0) > 0:
            subtitle = self.store._target(logical.removesuffix('.mp4') + '.srt')
            paths.extend((subtitle, subtitle.with_name(subtitle.name + '.copying')))
        for path in paths:
            try:
                path.lstat()
            except FileNotFoundError:
                continue
            return False
        return True

    def reconcile_interrupted_unit(self, job, actor, started_event, *, connection=None):
        """Settle an interrupted leaf only when there is no output footprint."""
        if not self.has_no_interrupted_output(job, actor, started_event, connection=connection):
            return None
        payload = started_event.payload
        request_id, generation, unit_key = (payload[key] for key in ('request_id', 'permit_generation', 'unit_key'))
        measured_id = f'event_{request_id}_{generation}_picture_fragment_output'
        measured = TaskEvent(measured_id, job.workspace_id, job.task_id, job.id,
            'picture_fragment_output_measured', {'request_id': request_id,
                'permit_generation': generation, 'consumption_known': True, 'output_bytes': 0})
        self.repository.execution_records.append_task_event(measured, connection=connection)
        receipt_id = f'event_{job.id}_picture_fragment_usage_{generation}'
        elapsed = max(0, (utc_now() - started_event.created_at).total_seconds())
        receipt = TaskEvent(receipt_id, job.workspace_id, job.task_id, job.id,
            'task_execution_unit_settled', {'usage_id': f'{request_id}:{generation}',
                'request_id': request_id, 'permit_generation': generation,
                'unit_key': unit_key, 'elapsed_seconds': elapsed, 'output_bytes': 0,
                'usage_source': 'picture_fragment_worker_output_measurement'})
        self.repository.execution_records.append_task_event(receipt, connection=connection)
        return receipt_id

    def execute(self, job, *, actor, context, publication_guard, on_write_started=None):
        request = context.scheduler._get(context.grant.request_id)
        with self.repository.execution_inputs.creation_execution_read() as conn:
            manifest = self.manifest(job, actor=actor, connection=conn)
            pending = self._next_from_manifest(job, manifest, request=request, connection=conn)
            if pending != (request.unit_key, request.resources):
                raise ValueError('画面窗口实际层配方与原许可不一致')
            unit = next(item for item in manifest['units'] if item['id'] == request.resources['picture_fragment_unit'])
            window, layers = self._window_and_layers(unit)
            if unit.get('reuse_basis') is not None and self._basis(job, window, layers, unit['recipe'],
                    source=unit['source'], threads=context.threads, connection=conn) != unit['reuse_basis']:
                raise ValueError('叶片原执行后端、字体或素材版本已变化')
            logical, directory, publication_file = self._layout(job, unit)
            subtitle_logical = logical.removesuffix('.mp4') + '.srt'
            subtitle_file = self.store._target(subtitle_logical)
            subtitle_temporary = subtitle_file.with_name(subtitle_file.name + '.copying')
            if os.path.lexists(directory):
                retry_directory = self._quit_retry_directory(conn, job, context.grant, directory,
                    (self.store._target(logical), publication_file, subtitle_file, subtitle_temporary))
                if retry_directory is None or os.path.lexists(retry_directory):
                    raise ValueError('原画面窗口留有执行文件，须按原回执恢复，不能覆盖')
                directory = retry_directory
            elif os.path.lexists(publication_file):
                raise ValueError('原画面窗口留有执行文件，须按原回执恢复，不能覆盖')
        if on_write_started is not None:
            on_write_started()
        directory.mkdir(parents=True)
        publication_file.parent.mkdir(parents=True, exist_ok=True)
        output = directory/'picture.mp4'
        started, published, published_subtitles = False, None, None
        staged = None
        subtitle_publication_started = False
        try:
            # A repeated file costs one decoder per layer, but lineage uses unique references.
            layered = window is not None and window.layered
            clips = window.clips if window is not None else []
            refs = list(dict.fromkeys(clip.source_path for clip in clips if clip is not None))
            sources = ({ref: manifest['sources'][ref] for ref in refs} if layered
                       else {refs[0]: unit['source']} if refs and unit.get('source') is not None else {})
            paths = {ref: Path(item['path']) for ref, item in sources.items()}
            digests = {}
            context.check()
            for ref, source in paths.items():
                with context.scheduler.stream_dependency_check(context.grant) as check_current:
                    digest = hashlib.sha256()
                    descriptor = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                    with os.fdopen(descriptor, 'rb') as reader:
                        before = _identity(source)
                        opened = os.fstat(reader.fileno())
                        opened_identity = {'device': opened.st_dev, 'inode': opened.st_ino, 'size_bytes': opened.st_size,
                            'mtime_ns': opened.st_mtime_ns, 'ctime_ns': opened.st_ctime_ns}
                        if opened_identity != before or before != sources[ref]['file_identity']:
                            raise ValueError('原画面来源文件描述符与封存stat不一致')
                        # Bound the reusable input buffer by the original CPU memory
                        # allowance. Do not retain source bytes across commands.
                        block_size = min(1024 * 1024, max(65536, self.budget.additional_memory_bytes // 16))
                        block = memoryview(bytearray(min(block_size, opened.st_size)))
                        while True:
                            # Use the scheduler's live local dependency check while
                            # streaming, with full input verification at both ends.
                            context.check_execution_limits()
                            check_current()
                            count = reader.readinto(block)
                            if not count:
                                break
                            digest.update(block[:count])
                        del block
                        after = os.fstat(reader.fileno())
                        if (_identity(source) != before
                                or (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns, opened.st_ctime_ns) !=
                                   (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns)):
                            raise ValueError('原画面来源在完整SHA期间已变化')
                if (manual := sources[ref].get('manual_window')) is not None and digest.hexdigest() != manual['sha256']:
                    raise ValueError('原画面来源内容与用户采用摘要不一致')
                digests[ref] = digest.hexdigest()
            if manifest['images']:
                context.check()
                montage = creation_task_montage_plan_from_payload(self.repository.get_creation_task_montage_plan(job.workspace_id, job.task_id))
                self.renderer.graphic_source_paths(job.workspace_id, job.task_id, montage.graphic_overlays, context)
            video_context = replace(context, max_output_bytes=request.resources.get('picture_video_output_bytes', context.max_output_bytes))
            # The renderer checks the grant before preparing input and after probing the output.
            inputs = paths if layered else next(iter(paths.values()), None)
            probed, stream = render_granted_picture_fragment(window, inputs, output, video_context, frame_layers=layers)
            if unit.get('subtitle_bytes', 0) > 0:
                from app.creation.subtitle_delivery_sidecar import atomic_write_subtitles

                subtitle_path = directory/'subtitles.srt'
                text = manifest['subtitle_text'].encode('utf-8')
                if len(text) != unit['subtitle_bytes'] or hashlib.sha256(text).hexdigest() != unit['subtitle_sha256']:
                    raise ValueError('原字幕sidecar大小或SHA与许可不一致')
                context.check()
                atomic_write_subtitles(subtitle_path, text, check=context.check)
                if output.stat().st_size + len(text) > context.max_output_bytes:
                    raise ValueError('画面与字幕真实总输出超出本单元许可')
                subtitle_publication_started = True
                published_subtitles = self.store.publish_file(subtitle_logical, subtitle_path,
                    temporary_path=subtitle_temporary, check=context.check, retain_failed_temporary=True)
                context.check()
            if any(_identity(path) != sources[ref]['file_identity'] for ref, path in paths.items()):
                raise ValueError('画面来源在编码期间已变化')
            # The grant still covers both copies. Only the video is consumed here.
            # The leaf manifest is in SQLite and subtitle files settle separately.
            mode = packet_publication_mode({'staging': directory, 'published': publication_file.parent})
            if mode == 'copy':
                # Keep the encoded staging measurable if copy admission fails before it can write.
                context.check()
            started = True
            if mode == 'atomic_rename':
                staged = StagedPublication({'staging': output, 'published': publication_file},
                    self.store._target(logical), with_manifest=False, probed=probed)
                published = staged.publish(self.store, logical, context)
            else:
                published = self.store.publish_file(logical, output, temporary_path=publication_file,
                    check=context.check, retain_failed_temporary=True)
            record = ArtifactRecord(unit['artifact_id'], job.workspace_id, job.task_id, 'picture_fragment', logical,
                published.sha256, published.size_bytes, job.id, refs + list(manifest['images']))
            facts = {**request.resources['picture_fragment'], 'recipe_digest': manifest['picture_recipe'],
                'producer_request_id': context.grant.request_id, 'producer_generation': context.grant.generation,
                'file_identity': _identity(self.store.resolve_file(logical))}
            if layered:
                facts['source_sha256_by_ref'] = digests
            else:
                facts['source_sha256'] = next(iter(digests.values()), None)
            if staged is not None:
                # Only an uninterrupted probe -> seal -> hash of the same inode
                # can certify the stream for another grant. Do not persist tags.
                facts['packet_probe_v1'] = {'sha256': published.sha256, 'stream': {
                    key: stream[key] for key in ('codec_type', 'codec_name', 'width', 'height', 'pix_fmt',
                        'avg_frame_rate', 'time_base', 'start_pts', 'has_b_frames', 'duration_ts', 'nb_read_packets')}}
            transform = TransformRun(id=f'transform_{record.id}', workspace_id=job.workspace_id, task_id=job.task_id,
                job_id=job.id, transform_type='picture_fragment', input_digest=unit['id'], input_refs=record.input_refs,
                output_refs=[logical], engine='h264-crf20-b0-fmp4/v1', parameters={'picture_fragment': facts,
                    'picture_fragment_recipe': unit['recipe'], 'manifest_digest': manifest['digest'],
                    **(stored_render_scope(manifest) or {})},
                status='succeeded', started_at=utc_now(), finished_at=utc_now())
            with self.repository._connect() as conn:
                conn.execute('BEGIN IMMEDIATE')
                publication_guard(conn)
                self.manifest(job, actor=actor, connection=conn)
                if unit.get('reuse_basis') is not None and self._basis(job, window, layers,
                        unit['recipe'], source=unit['source'], threads=context.threads, connection=conn) != unit['reuse_basis']:
                    raise ValueError('叶片生产期间原后端、字体或素材版本已变化')
                if staged is not None and staged.measured_bytes(published) is None:
                    raise OSError('无法核实画面分段发布文件与原暂存身份')
                self.repository.execution_records.create_artifact_record(record, connection=conn)
                self.repository.lineage_records.create_transform_run(transform, connection=conn)
                if published_subtitles is not None:
                    subtitle_id = f'artifact_subtitles_{unit["id"]}'
                    embedded = manifest.get('sidecar', {}).get('embedded_unit_id') == unit['id']
                    subtitle_refs = ([f"timeline:{manifest['head']}"] if embedded else
                        [f'montage-plan://{job.task_id}/{self.repository.get_creation_task_montage_plan(job.workspace_id, job.task_id, connection=conn)["id"]}'])
                    subtitle_record = ArtifactRecord(subtitle_id, job.workspace_id, job.task_id, 'subtitle_track',
                        subtitle_logical, published_subtitles.sha256, published_subtitles.size_bytes, job.id,
                        subtitle_refs)
                    self.repository.execution_records.create_artifact_record(subtitle_record, connection=conn)
                    self.repository.lineage_records.create_transform_run(TransformRun(id=f'transform_{subtitle_id}',
                        workspace_id=job.workspace_id, task_id=job.task_id, job_id=job.id,
                        transform_type='subtitle_render', input_digest=unit['id'], input_refs=subtitle_record.input_refs,
                        output_refs=[subtitle_logical], engine='subtitle-sidecar/v3' if embedded else 'subtitle-sidecar/v1', parameters={
                            **(stored_render_scope(manifest) or {}),
                            'manifest_digest': manifest['digest'], 'producer_request_id': context.grant.request_id,
                            'producer_generation': context.grant.generation, 'file_identity': _identity(self.store.resolve_file(subtitle_logical))},
                        status='succeeded', started_at=utc_now(), finished_at=utc_now()), connection=conn)
                    for index, reference in enumerate(subtitle_record.input_refs):
                        self.repository.lineage_records.create_dependency_edge(DependencyEdge(f'edge_{subtitle_id}_{index}',
                            job.workspace_id, job.task_id, reference, subtitle_logical, f'transform_{subtitle_id}'), connection=conn)
                for index, reference in enumerate(record.input_refs):
                    self.repository.lineage_records.create_dependency_edge(DependencyEdge(f'edge_{record.id}_{index}', job.workspace_id,
                        job.task_id, reference, logical, transform.id), connection=conn)
            return record
        finally:
            total, known = 0, (not (staged is None and started and published is None and not publication_file.exists())
                and not (subtitle_publication_started and published_subtitles is None and not subtitle_temporary.exists()))
            try:
                def unreadable(error):
                    raise error
                for root, directories, names in os.walk(directory, onerror=unreadable):
                    for name in directories:
                        if not stat.S_ISDIR((Path(root)/name).lstat().st_mode):
                            raise ValueError('画面临时文件目录身份不可核实')
                    for name in names:
                        path = Path(root)/name
                        if staged is None or path != output:
                            total += _identity(path)['size_bytes']
                if staged is not None:
                    video_bytes = staged.measured_bytes(published)
                    if video_bytes is None:
                        known = False
                    else:
                        total += video_bytes
                elif published is not None:
                    total += published.size_bytes
                elif publication_file.exists():
                    total += _identity(publication_file)['size_bytes']
                if published_subtitles is not None:
                    total += published_subtitles.size_bytes
                elif subtitle_temporary.exists():
                    total += _identity(subtitle_temporary)['size_bytes']
            except (OSError, ValueError):
                known = False
            with self.repository._connect() as conn:
                self.repository.execution_records.append_task_event(TaskEvent(self.measured_event_id(context.grant), job.workspace_id,
                    job.task_id, job.id, 'picture_fragment_output_measured', {'request_id': context.grant.request_id,
                        'permit_generation': context.grant.generation, 'consumption_known': known,
                        'output_bytes': total if known else None}), connection=conn)

    @staticmethod
    def measured_event_id(grant):
        return f'event_{grant.request_id}_{grant.generation}_picture_fragment_output'

    def completed_artifact_ids(self, job, *, actor, connection=None):
        with self.repository.execution_inputs.creation_execution_read(connection) as conn:
            manifest = self.manifest(job, actor=actor, connection=conn)
            if manifest is None or self._next_from_manifest(job, manifest, connection=conn) is not None:
                return None
            return self._artifact_ids(manifest)


    def subtitle_artifact(self, job, *, actor, connection=None):
        if connection is None:
            with self.repository.execution_inputs.creation_execution_read() as conn:
                return self.subtitle_artifact(job, actor=actor, connection=conn)
        manifest = self.manifest(job, actor=actor, connection=connection)
        if manifest is not None and manifest['version'] == 'picture-fragment-assembly/v3':
            from app.creation.subtitle_delivery_sidecar import completed_sidecar
            return completed_sidecar(self.repository, self.store, job, manifest, connection=connection)
        if manifest is None or 'subtitle_bytes' not in manifest['units'][-1]:
            raise ValueError('原画面检查点没有真实字幕sidecar，不能冒用文本输出')
        unit = manifest['units'][-1]
        if unit['subtitle_bytes'] == 0:
            return None
        self.packet._parent(job, unit['artifact_id'], manifest['picture_recipe'], connection=connection)
        record = self.repository.execution_records.get_artifact_record(job.workspace_id, f'artifact_subtitles_{unit["id"]}')
        transform = self.repository.lineage_records.get_transform_run(job.workspace_id, f'transform_{record.id}')
        if (record.producer_job_id != job.id or record.task_id != job.task_id or record.kind != 'subtitle_track'
                or record.sha256 != unit['subtitle_sha256'] or record.size_bytes != unit['subtitle_bytes']
                or transform.input_digest != unit['id'] or transform.status != 'succeeded'
                or transform.job_id != job.id or transform.output_refs != [record.logical_ref]
                or transform.parameters['manifest_digest'] != manifest['digest']
                or _identity(self.store.resolve_file(record.logical_ref)) != transform.parameters['file_identity']):
            raise ValueError('原字幕sidecar缺少成功来源、完整时钟或真实文件检查点')
        return record
