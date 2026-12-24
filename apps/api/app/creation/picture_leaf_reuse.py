"""Validate an adopted hard-cut leaf as a read-only, generation-bound input."""
from functools import lru_cache
import hashlib
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import sys

from app.creation.render_generation import adopted_manifest, adopted_render, settled_render_producer
from app.montage import PICTURE_FRAGMENT_CONTRACT


def file_identity(path):
    return _regular_identity(Path(path).lstat())


def _regular_identity(info):
    if not stat.S_ISREG(info.st_mode):
        raise ValueError('画面输入或产物不是普通文件')
    return {'device': info.st_dev, 'inode': info.st_ino, 'size_bytes': info.st_size,
            'mtime_ns': info.st_mtime_ns, 'ctime_ns': info.st_ctime_ns}


def layered_revisions(repo, montage, *, connection):
    """Bind segment edits even when the registered video file has not changed."""
    from app.materials.source_files import material_segment_eligible
    from app.media.video_track_picture import needs_composition, render_picture_spans
    if not any(needs_composition(clip) for clip in montage.clips):
        return {}
    spans = render_picture_spans(montage)
    if not any(span.overlays for span in spans):
        return {}
    visible = {clip.id: clip for span in spans for clip in (span.clip, *span.overlays) if clip is not None}
    revisions, assets = {}, {}
    for clip in visible.values():
        if clip.asset_id not in assets:
            assets[clip.asset_id] = repo.get_asset(montage.workspace_id, clip.asset_id, connection=connection)
        asset = assets[clip.asset_id]
        revision = {'asset_id': asset.id, 'updated_at': asset.updated_at.isoformat()}
        if clip.segment_id is not None:
            segment = next((part for part in asset.segments if part.id == clip.segment_id), None)
            if (segment is None or not segment.start_seconds <= clip.source_start_seconds
                    < clip.source_end_seconds <= segment.end_seconds):
                raise ValueError('叠层镜头超出了所选素材范围，请重新选择素材。')
            if not material_segment_eligible(asset, segment, montage.workspace_id):
                raise ValueError('所选素材片段已不可用，请检查使用限制或重新选择素材。')
            revision.update(segment_id=segment.id, segment_version=segment.version)
        revisions.setdefault(clip.source_path, {})[clip.id] = revision
    return revisions


def _installed(path):
    resolved = Path(path).resolve(strict=True)
    return {'path': os.fspath(resolved), 'file_identity': file_identity(resolved)}


def _implementation(module):
    return _installed(sys.executable if getattr(sys, 'frozen', False) and not Path(module.__file__).is_file()
        else module.__file__)


@lru_cache(maxsize=32)
def _content_digest(path, revision):
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    with os.fdopen(os.open(path, flags), 'rb') as stream:
        if tuple(_regular_identity(os.fstat(stream.fileno())).values()) != revision:
            raise OSError('运行时文件在打开期间被替换')
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        if tuple(_regular_identity(os.fstat(stream.fileno())).values()) != revision:
            raise OSError('运行时文件在核对摘要期间变化')
    return digest


def _verified_content(path):
    identity = file_identity(path)
    digest = _content_digest(path, tuple(identity.values()))
    if file_identity(path) != identity:
        raise OSError('运行时文件已变化')
    return {'file_identity': identity, 'sha256': digest}


def picture_basis(window, layers, recipe, asset, *, threads, backend_identity):
    """Only use the narrow runtime whose inputs can be pinned, not fallback fonts/graphics."""
    from PIL import Image, ImageDraw, ImageFont, features
    from app import montage
    from app.materials.source_files import material_segment_eligible
    if backend_identity is None:
        return None
    families = set()
    for layer in layers:
        if layer.kind != 'subtitle':
            return None
        family = layer.value.subtitle_style.get('font_family')
        # Match the worker's explicit-family rules without claiming its
        # fallback font or changing when invalid styles fail production.
        if not isinstance(family, str) or not family.strip():
            return None
        families.add(family.strip())
    # The one-file archive is not evidence of which native raster libraries
    # were loaded after extraction. Regenerate captioned frames in that case.
    if families and getattr(sys, 'frozen', False):
        return None
    ffmpeg, ffprobe = shutil.which('ffmpeg'), shutil.which('ffprobe')
    if not ffmpeg or not ffprobe:
        return None
    segment = None
    if window.clip.segment_id is not None:
        segment = next((item for item in asset.segments if item.id == window.clip.segment_id), None)
        if (segment is None or not material_segment_eligible(asset, segment, asset.workspace_id)
                or not segment.start_seconds <= window.clip.source_start_seconds < window.clip.source_end_seconds <= segment.end_seconds):
            return None
    fonts = {}
    try:
        for family in sorted(families):
            path, face = montage._resolve_subtitle_font(family)
            fonts[family] = {'file': _installed(path), 'face': face}
        raster = [_implementation(module) for module in
                  (Image, ImageDraw, ImageFont, Image.core, ImageFont.core)] if fonts else []
        runtime = {"ffmpeg": _installed(ffmpeg), "ffprobe": _installed(ffprobe),
            "renderer": _implementation(montage),
            "os": list(os.uname()) if hasattr(os, "uname") else list(platform.uname()),
            "raster": raster,
            "freetype": features.version_module("freetype2") if fonts else None,
            "raqm": features.version_feature("raqm") if fonts else None,
            "fonts": fonts}
    except (OSError, ValueError):
        return None
    return {'contract': PICTURE_FRAGMENT_CONTRACT, 'recipe': recipe, 'threads': threads,
        'backend_identity': backend_identity,
        'asset_id': asset.id, 'asset_revision': asset.updated_at.isoformat(),
        'segment_version': segment.version if segment is not None else None,
        'first_frame': window.timeline_start_frame, 'packet_count': window.frame_count, 'runtime': runtime}


def picture_history(repo, job, adoption, *, connection):
    version, facts, _scope = adoption
    payload = adopted_manifest(repo, job, adoption, field='picture_fragment_manifest_event_id',
        suffix='picture_fragment_manifest', event_type='picture_fragment_manifest', connection=connection)
    if payload['head'] != version.parent_version_id:
        raise ValueError('历史画面清单不属于原采用输入')
    if payload['version'] != 'picture-fragment-assembly/v3':
        return None
    if facts['picture_fragment_manifest_digest'] != payload['digest']:
        raise ValueError('历史采用未封存原画面清单摘要')
    return payload


def leaf_reference(origin_version, unit, record, transform, manifest):
    facts = transform.parameters['picture_fragment']
    return {'origin_version_id': origin_version, 'origin_manifest_digest': manifest['digest'],
        'unit_id': unit['id'], 'artifact_id': record.id, 'sha256': record.sha256, 'size_bytes': record.size_bytes,
        'transform_id': transform.id, 'producer_request_id': facts['producer_request_id'],
        'permit_generation': facts['producer_generation'], 'file_identity': facts['file_identity'],
        'source_sha256': facts['source_sha256']}


def picture_leaf_reader(repo, store, job, *, connection):
    """Use only within one batch in the caller's transaction. Never retain a leaf verdict."""
    @lru_cache(maxsize=1 if connection is not None and connection.in_transaction else 0)
    def history(version_id):
        adoption = adopted_render(repo, job, version_id, connection=connection)
        return adoption, picture_history(repo, job, adoption, connection=connection)

    def read_leaf(ref, basis, current_source, *, selecting=False):
        adoption, old = history(ref['origin_version_id'])
        return _verify_leaf(repo, store, job, ref, basis, current_source, adoption, old,
            connection=connection, selecting=selecting)

    return read_leaf


def _verify_leaf(repo, store, job, ref, basis, current_source, adoption, old, *, connection, selecting):
    unit = next((u for u in old['units'] if u['id'] == ref['unit_id']), None) if old is not None else None
    if (unit is None or unit.get('reuse') is not None or unit.get('reuse_basis') is None
            or unit['reuse_basis'] != basis or 'video_refs' in basis['recipe']
            or unit['source'] != current_source or unit['artifact_id'] != ref['artifact_id']):
        raise ValueError('历史叶片没有相同配方的原生产检查点')
    record = repo.execution_records.get_artifact_record(job.workspace_id, unit['artifact_id'], connection=connection)
    transform = repo.lineage_records.get_transform_run(job.workspace_id, f'transform_{record.id}', connection=connection)
    facts = transform.parameters['picture_fragment']
    resources = settled_render_producer(repo, job, transform=transform, scope=adoption[2], kind='creation_render',
        unit_key=f'render:picture-fragment:v1:{unit["id"]}', measured_suffix='picture_fragment_output', connection=connection)
    if ((record.task_id, record.producer_job_id, record.kind) != (job.task_id, job.id, 'picture_fragment')
            or (transform.task_id, transform.job_id, transform.transform_type, transform.status, transform.engine)
                != (job.task_id, job.id, 'picture_fragment', 'succeeded', PICTURE_FRAGMENT_CONTRACT)
            or transform.input_digest != unit['id'] or transform.input_refs != record.input_refs
            or transform.output_refs != [record.logical_ref] or not record.input_refs
            or record.input_refs[0] != unit['source_ref']
            or transform.parameters['manifest_digest'] != old['digest']
            or resources['picture_fragment_manifest_digest'] != old['digest']
            or resources['picture_fragment_unit'] != unit['id']
            or resources['picture_recipe_digest'] != old['picture_recipe'] or facts['recipe_digest'] != old['picture_recipe']
            or resources['picture_fragment_recipe'] != basis['recipe']
            or transform.parameters['picture_fragment_recipe'] != basis['recipe']
            or resources['threads'] != basis['threads']
            or resources['picture_fragment'] != {key: basis[key] for key in ('first_frame','packet_count','contract')}
            or any(facts[k] != v for k,v in resources['picture_fragment'].items())
            or re.fullmatch('[0-9a-f]{64}', facts['source_sha256']) is None):
        raise ValueError('历史叶片原许可与配方、时钟或变换不一致')
    path = store.resolve_file(record.logical_ref)
    if file_identity(path) != facts['file_identity'] or facts['file_identity']['size_bytes'] != record.size_bytes:
        raise ValueError('历史叶片文件已替换或失效')
    checked = leaf_reference(adoption[0].id, unit, record, transform, old)
    if (any(checked[key] != value for key, value in ref.items()) if selecting else checked != ref):
        raise ValueError('历史叶片引用与原产物不一致')
    return checked, (record, path, facts)
