"""Validate an adopted hard-cut leaf as a read-only, generation-bound input."""
from functools import lru_cache
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import struct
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


def _installed(path):
    resolved = Path(path).resolve(strict=True)
    return {'path': os.fspath(resolved), 'file_identity': file_identity(resolved)}


def _implementation(module):
    return _installed(sys.executable if getattr(sys, 'frozen', False) and not Path(module.__file__).is_file()
        else module.__file__)


@lru_cache(maxsize=32)
def _content_digest(path, revision):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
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


@lru_cache(maxsize=4)
def _packaged_pillow_libraries(executable, revision):
    # Read only the PyInstaller 6 CArchive table of contents. The Mach-O code
    # signature can follow the archive cookie, so search backwards for it.
    magic = b'MEI\014\013\012\013\016'
    cookie = struct.Struct('!8sIIII64s')
    entry = struct.Struct('!IIIIBc')
    with os.fdopen(os.open(executable, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
        original = _regular_identity(os.fstat(stream.fileno()))
        if tuple(original.values()) != revision:
            raise OSError('原包已变化')
        end = original['size_bytes']
        while end >= len(magic):
            start = max(0, end - 8192)
            stream.seek(start)
            offset = stream.read(end - start).rfind(magic)
            if offset >= 0:
                cookie_at = start + offset
                break
            end = start + len(magic) - 1
        else:
            raise OSError('缺少原包文件清单')
        stream.seek(cookie_at)
        _, archive_size, toc_offset, toc_size, _, _ = cookie.unpack(stream.read(cookie.size))
        archive_at = cookie_at + cookie.size - archive_size
        if (archive_at < 0 or not 0 < toc_size <= 16 * 1024**2
                or archive_at + toc_offset + toc_size != cookie_at):
            raise OSError('原包文件清单超出归档范围')
        stream.seek(archive_at + toc_offset)
        toc = stream.read(toc_size)
        if len(toc) != toc_size or _regular_identity(os.fstat(stream.fileno())) != original:
            raise OSError('原包文件清单不完整或已变化')

    libraries = set()
    cursor = 0
    while cursor < len(toc):
        length, _, _, _, _, kind = entry.unpack_from(toc, cursor)
        if not entry.size < length <= len(toc) - cursor:
            raise OSError('原包文件清单条目无效')
        name = toc[cursor + entry.size:cursor + length].split(b'\0', 1)[0]
        if kind in (b'b', b'x') and re.fullmatch(rb'PIL/\.dylibs/[^/]+\.dylib', name):
            libraries.add(os.fsdecode(name))
        cursor += length
    return frozenset(libraries)


def _frozen_pillow_identity(image_core, font_core):
    """Identify the current macOS one-file bundle, including its Pillow dylib aliases."""
    extraction = getattr(sys, '_MEIPASS', None)
    if not isinstance(extraction, str) or not Path(extraction).is_absolute():
        raise OSError('缺少受信解包目录')
    extraction = Path(extraction)
    root = extraction.resolve(strict=True)
    original = root.stat()
    if extraction.is_symlink() or not root.name.startswith('_MEI') or not stat.S_ISDIR(original.st_mode):
        raise OSError('无法核对单文件包解包边界')
    if any(value and name.startswith('DYLD_') for name, value in os.environ.items()):
        raise OSError('无法核对被覆盖的原生库加载路径')
    executable = Path(sys.executable).resolve(strict=True)
    package = _verified_content(executable)

    def bundled(path):
        if path.resolve(strict=True) != path or not path.is_relative_to(root):
            raise OSError('解包文件超出原包范围')
        return _verified_content(path)['sha256']

    contents = {}
    for module, name in ((image_core, '_imaging'), (font_core, '_imagingft')):
        origin = getattr(module, '__file__', None)
        if not isinstance(origin, str):
            raise OSError('Pillow 原生扩展来源不可核对')
        path = Path(origin)
        if path.is_relative_to(extraction):
            relative = path.relative_to(extraction)
        else:
            relative = path.relative_to(root)
        if relative.parent != Path('PIL') or not re.fullmatch(rf'{name}\.[^/]+\.so', relative.name):
            raise OSError('Pillow 原生扩展不属于已知包布局')
        contents[relative.as_posix()] = bundled(root / relative)

    dylibs = root / 'PIL' / '.dylibs'
    if dylibs.resolve(strict=True) != dylibs or not dylibs.is_dir():
        raise OSError('缺少包内 Pillow 依赖')
    expected = _packaged_pillow_libraries(executable, tuple(package['file_identity'].values()))
    dependencies = sorted(dylibs.glob('*.dylib'))
    if {library.relative_to(root).as_posix() for library in dependencies} != expected:
        raise OSError('解包后的 Pillow 动态库与原包文件清单不一致')
    if not all(any(library.name.startswith(stem) for library in dependencies)
            for stem in ('libfreetype.', 'libharfbuzz.')):
        raise OSError('缺少包内 Pillow 动态库')
    for library in dependencies:
        # Mach-O rpaths point to the extraction root. Only the aliases created
        # by this archive may redirect into the packaged Pillow dependencies.
        alias = root / library.name
        if alias.readlink() != library.relative_to(root) or alias.resolve(strict=True) != library:
            raise OSError('Pillow 动态库别名已变化')
        contents[library.relative_to(root).as_posix()] = bundled(library)
    if (not os.path.samestat(original, extraction.stat())
            or Path(sys.executable).resolve(strict=True) != executable
            or file_identity(executable) != package['file_identity']):
        raise OSError('原包或解包目录在核对期间已被替换')

    return {'kind': 'pyinstaller-macos-pillow-v2',
        'package': {'path': str(executable), **package}, 'contents': contents}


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
        raster = [_implementation(module) for module in (Image, ImageDraw, ImageFont)] if fonts else []
        if fonts:
            if getattr(sys, 'frozen', False) and sys.platform == 'darwin':
                try:
                    raster.append(_frozen_pillow_identity(Image.core, ImageFont.core))
                except (OSError, ValueError, RuntimeError, struct.error):
                    return None
            else:
                raster.extend(_implementation(module) for module in (Image.core, ImageFont.core))
        runtime = {'ffmpeg': _installed(ffmpeg), 'ffprobe': _installed(ffprobe),
            'renderer': _implementation(montage),
            'os': list(os.uname()) if hasattr(os, 'uname') else None,
            'raster': raster,
            'freetype': features.version_module('freetype2') if fonts else None,
            'raqm': features.version_feature('raqm') if fonts else None,
            'fonts': fonts}
    except OSError:
        return None
    if not runtime['os']:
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
    if (unit is None or unit.get('reuse') is not None or unit['reuse_basis'] != basis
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
