from copy import deepcopy
from datetime import datetime, timezone
import os
import sys
from types import SimpleNamespace

import pytest
from PIL import Image, ImageFont

from app.creation import picture_leaf_reuse as reuse


@pytest.fixture
def raster_case(tmp_path, monkeypatch):
    executable = tmp_path / "api-server"
    executable.write_bytes(b"packaged executable")
    tool = tmp_path / "media-tool"
    tool.write_bytes(b"backend tool")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(executable))
    monkeypatch.setattr(reuse.shutil, "which", lambda _: str(tool))
    window = SimpleNamespace(clip=SimpleNamespace(segment_id=None), timeline_start_frame=0, frame_count=30)
    asset = SimpleNamespace(id="material", updated_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
    subtitle = SimpleNamespace(kind="subtitle", value=SimpleNamespace(subtitle_style={"font_family": "QA"}))

    def basis(*, layers=(subtitle,), backend="sealed-backend"):
        return reuse.picture_basis(window, layers, {"digest": "recipe"}, asset, threads=1, backend_identity=backend)

    return basis


def test_unverified_frozen_raster_has_no_reuse_basis(raster_case):
    assert raster_case() is None
    uncaptioned = raster_case(layers=())
    assert uncaptioned is not None
    assert uncaptioned["runtime"]["raster"] == []
    assert raster_case(layers=(), backend="other-backend") != uncaptioned


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFO replacement")
def test_runtime_read_rejects_fifo_replacement_without_waiting(tmp_path, monkeypatch):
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
        reuse._content_digest(path, revision)


def test_old_path_based_raster_does_not_authorize_leaf_reuse(raster_case, monkeypatch):
    current = raster_case(layers=())
    old = deepcopy(current)
    old["runtime"]["raster"] = [reuse._implementation(Image.core), reuse._implementation(ImageFont.core)]
    source = {'path': 'same-source'}
    manifest = {'units': [{'id': 'unit', 'artifact_id': 'artifact', 'reuse_basis': old, 'source': source}]}
    monkeypatch.setattr(reuse, 'adopted_render', lambda *_, **__: object())
    monkeypatch.setattr(reuse, 'picture_history', lambda *_, **__: manifest)

    job = SimpleNamespace()
    reference = {'origin_version_id': 'old-version', 'unit_id': 'unit', 'artifact_id': 'artifact'}
    with pytest.raises(ValueError, match='历史叶片没有相同配方'):
        reuse.picture_leaf_reader(None, None, job, connection=None)(reference, current, source)
