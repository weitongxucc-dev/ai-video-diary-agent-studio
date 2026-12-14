from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import os
import struct
import sys
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw, ImageFont

from app import montage
from app.creation import picture_leaf_reuse as reuse


LIBRARIES = ('libfreetype.6.dylib', 'libharfbuzz.0.dylib', 'libjpeg.62.4.0.dylib')


@pytest.fixture
def raster_case(tmp_path, monkeypatch):
    for variable in os.environ:
        if variable.startswith('DYLD_'):
            monkeypatch.delenv(variable)
    executable = tmp_path / 'api-server'
    toc = b''
    for library in LIBRARIES:
        name = f'PIL/.dylibs/{library}'.encode()
        length = (18 + len(name) + 16) // 16 * 16
        toc += struct.pack('!IIIIBc', length, 0, 0, 0, 0, b'b') + name.ljust(length - 18, b'\0')
    cookie = struct.pack('!8sIIII64s', b'MEI\014\013\012\013\016', len(toc) + 88, 0, len(toc), 311, b'Python')
    executable.write_bytes(b'original bootloader' + toc + cookie + b'\0' * 9000)
    font = tmp_path / 'font.ttc'
    font.write_bytes(b'explicit font family')
    tool = tmp_path / 'tool'
    tool.write_bytes(b'backend tool')
    monkeypatch.setattr(sys, 'platform', 'darwin')
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, 'executable', str(executable))
    monkeypatch.setattr(reuse.shutil, 'which', lambda _: str(tool))
    monkeypatch.setattr(montage, '_resolve_subtitle_font', lambda _: (font, 1))
    window = SimpleNamespace(clip=SimpleNamespace(segment_id=None), timeline_start_frame=0, frame_count=30)
    asset = SimpleNamespace(id='material', updated_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
    subtitle = SimpleNamespace(kind='subtitle', value=SimpleNamespace(subtitle_style={'font_family': 'QA'}))

    def unpack(name):
        root = tmp_path / name
        pillow = root / 'PIL'
        libs = pillow / '.dylibs'
        libs.mkdir(parents=True)
        for module, package_name in [(montage, 'app/montage.py'), (Image, 'PIL/Image.py'),
                (ImageDraw, 'PIL/ImageDraw.py'), (ImageFont, 'PIL/ImageFont.py')]:
            monkeypatch.setattr(module, '__file__', str(root / package_name))
        for module, name in ((Image.core, '_imaging'), (ImageFont.core, '_imagingft')):
            extension = pillow / f'{name}.cpython-311-darwin.so'
            extension.write_bytes(name.encode())
            monkeypatch.setattr(module, '__file__', str(extension))
        for name in LIBRARIES:
            library = libs / name
            library.write_bytes(name.encode())
            (root / name).symlink_to(library.relative_to(root))
        monkeypatch.setattr(sys, '_MEIPASS', str(root), raising=False)
        return root

    def basis(*, layers=(subtitle,), backend='sealed-backend'):
        return reuse.picture_basis(window, layers, {'digest': 'recipe'}, asset, threads=1, backend_identity=backend)

    return SimpleNamespace(unpack=unpack, basis=basis, executable=executable, font=font)


def test_same_frozen_raster_reuses_across_extractions(raster_case):
    first = raster_case.unpack('_MEIoriginal')
    original = raster_case.basis()
    assert original is not None
    native = original['runtime']['raster'][-1]
    assert native['kind'] == 'pyinstaller-macos-pillow-v2'
    assert set(native['contents']) == {
        'PIL/_imaging.cpython-311-darwin.so', 'PIL/_imagingft.cpython-311-darwin.so',
        *(f'PIL/.dylibs/{name}' for name in LIBRARIES),
    }

    second = raster_case.unpack('_MEIrestart')
    extension = 'PIL/_imagingft.cpython-311-darwin.so'
    assert reuse.file_identity(first / extension) != reuse.file_identity(second / extension)
    assert raster_case.basis() == original
    assert raster_case.basis(backend='other-backend') != original
    raster_case.font.write_bytes(b'replaced font')
    assert raster_case.basis() != original


@pytest.mark.parametrize('change', [
    'PIL/_imagingft.cpython-311-darwin.so',
    'PIL/.dylibs/libfreetype.6.dylib',
    'api-server',
])
def test_frozen_raster_content_changes_invalidate_basis(raster_case, change):
    raster_case.unpack('_MEIoriginal')
    original = raster_case.basis()
    second = raster_case.unpack('_MEIrestart')
    assert raster_case.basis() == original
    target = (second / change) if change != 'api-server' else raster_case.executable
    # Keep the apparent size and mtime while changing the bytes.
    before = target.stat()
    if change == 'api-server':
        with target.open('r+b') as stream:
            stream.write(b'x')
    else:
        target.write_bytes(b'x' * before.st_size)
    os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
    new = raster_case.basis()
    assert new is not None
    old_native, new_native = (basis['runtime']['raster'][-1] for basis in (original, new))
    if change == 'api-server':
        assert new_native['package']['sha256'] != old_native['package']['sha256']
    else:
        assert new_native['contents'][change] != old_native['contents'][change]


def test_replacing_the_installed_package_invalidates_its_proof(raster_case):
    raster_case.unpack('_MEIoriginal')
    original = raster_case.basis()['runtime']['raster'][-1]['package']
    executable = raster_case.executable
    replacement = executable.with_suffix('.new')
    replacement.write_bytes(executable.read_bytes())
    replacement.replace(executable)
    current = raster_case.basis()['runtime']['raster'][-1]['package']
    assert current['sha256'] == original['sha256']
    assert current['file_identity'] != original['file_identity']


@pytest.mark.parametrize('change', ['outside', 'extension_symlink', 'alias', 'missing_root', 'loader_override'])
def test_unverified_frozen_raster_has_no_reuse_basis(raster_case, tmp_path, monkeypatch, change):
    root = raster_case.unpack('_MEIoriginal')
    outside = tmp_path / '_imaging.cpython-311-darwin.so'
    outside.write_bytes(b'identical')
    if change == 'outside':
        monkeypatch.setattr(Image.core, '__file__', str(outside))
    elif change == 'extension_symlink':
        extension = Path(Image.core.__file__)
        extension.unlink()
        extension.symlink_to(outside)
    elif change == 'alias':
        alias = root / 'libfreetype.6.dylib'
        alias.unlink()
        alias.symlink_to(outside)
    elif change == 'missing_root':
        monkeypatch.delattr(sys, '_MEIPASS')
    else:
        monkeypatch.setenv('DYLD_LIBRARY_PATH', str(tmp_path))
    assert raster_case.basis() is None
    assert raster_case.basis(layers=()) is not None


def test_declared_library_missing_from_two_extractions_cannot_be_reused(raster_case, tmp_path):
    outside = tmp_path / 'libjpeg.62.4.0.dylib'
    for index in (1, 2):
        root = raster_case.unpack(f'_MEIincomplete{index}')
        library = root / 'PIL' / '.dylibs' / outside.name
        alias = root / outside.name
        library.unlink()
        alias.unlink()
        outside.write_bytes(f'outside library revision {index}'.encode())
        alias.symlink_to(outside)
        assert raster_case.basis() is None


def test_unknown_package_manifest_cannot_authorize_reuse(raster_case):
    raster_case.unpack('_MEIoriginal')
    raster_case.executable.write_bytes(b'missing archive table of contents')
    assert raster_case.basis() is None


@pytest.mark.parametrize('read', [reuse._content_digest, reuse._packaged_pillow_libraries])
def test_runtime_read_rejects_fifo_replacement_without_waiting(tmp_path, monkeypatch, read):
    path = tmp_path / 'api-server'
    path.write_bytes(b'normal file')
    revision = tuple(reuse.file_identity(path).values())
    open_file = os.open

    def replace_then_open(path, flags):
        assert flags & os.O_NONBLOCK
        path.unlink()
        os.mkfifo(path)
        return open_file(path, flags)

    monkeypatch.setattr(os, 'open', replace_then_open)
    with pytest.raises(ValueError, match='不是普通文件'):
        read(path, revision)


def test_old_path_based_raster_does_not_authorize_leaf_reuse(raster_case, monkeypatch):
    raster_case.unpack('_MEIoriginal')
    current = raster_case.basis()
    old = deepcopy(current)
    old['runtime']['raster'] = old['runtime']['raster'][:3] + [
        reuse._implementation(module) for module in (Image.core, ImageFont.core)]
    source = {'path': 'same-source'}
    manifest = {'units': [{'id': 'unit', 'artifact_id': 'artifact', 'reuse_basis': old, 'source': source}]}
    monkeypatch.setattr(reuse, 'adopted_render', lambda *_, **__: object())
    monkeypatch.setattr(reuse, 'picture_history', lambda *_, **__: manifest)

    job = SimpleNamespace()
    reference = {'origin_version_id': 'old-version', 'unit_id': 'unit', 'artifact_id': 'artifact'}
    with pytest.raises(ValueError, match='历史叶片没有相同配方'):
        reuse.picture_leaf_reader(None, None, job, connection=None)(reference, current, source)
