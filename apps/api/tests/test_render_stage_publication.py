"""Single-grant artifact publication with synthetic files and a controlled clock."""
from contextlib import contextmanager
import os
from threading import Event
from types import SimpleNamespace

import pytest

from app import creation_execution
from app.artifact_store import ArtifactStore
from app.creation.render_stage_use_case import RenderStageUseCase
from app.creation_execution import CpuRenderGrantContext
from app.granted_subprocess import GrantedCommandCancelled, GrantedCommandTimeout


LOGICAL_REF = "artifacts/task/job/preview.mp4"
TEST_BYTES = b"a" * (3 * 1024 * 1024)


@pytest.fixture
def publication(tmp_path, monkeypatch):
    store = ArtifactStore(tmp_path)
    stage = RenderStageUseCase(None, SimpleNamespace(artifact_store=store), None, None, None)
    staging = store.storage_root / ".job-staging" / "inner-job"
    staging.mkdir(parents=True)
    source = staging / "preview.mp4"
    source.write_bytes(TEST_BYTES)
    clock = SimpleNamespace(now=10.0)
    monkeypatch.setattr(creation_execution, "time", SimpleNamespace(monotonic=lambda: clock.now))
    cancel = Event()
    held_grant = object()
    checks = SimpleNamespace(resource_samples=0, dependencies=0, on_check=lambda: None)

    def assert_grant(grant):
        assert grant is held_grant
        checks.resource_samples += 1

    @contextmanager
    def stream_dependency_check(grant):
        assert grant is held_grant

        def verify():
            checks.dependencies += 1
            checks.on_check()

        yield verify

    scheduler = SimpleNamespace(assert_grant=assert_grant, stream_dependency_check=stream_dependency_check)
    context = CpuRenderGrantContext(scheduler, held_grant, 20.0, len(TEST_BYTES), 1, cancel)
    return SimpleNamespace(store=store, stage=stage, source=source, clock=clock,
                           cancel=cancel, checks=checks, context=context)


def test_same_volume_publication_consumes_staged_file_without_creating_a_copy(publication):
    p = publication
    source_stat = p.source.stat()

    actual = p.stage._publish_render_artifact(LOGICAL_REF, p.source, p.context)

    assert not p.source.exists()
    assert p.store.resolve_file(LOGICAL_REF).stat().st_ino == source_stat.st_ino
    assert p.store.resolve_file(LOGICAL_REF).read_bytes() == TEST_BYTES
    assert actual == p.store.describe(LOGICAL_REF)
    assert p.checks.dependencies > p.checks.resource_samples
    assert p.checks.resource_samples == 2


@pytest.mark.parametrize("operation", ["publish", "read_existing"])
@pytest.mark.parametrize("interruption", ["cancel", "deadline", "grant_lost"])
def test_stream_interruption_cannot_publish_or_reuse_artifact(publication, operation, interruption):
    p = publication
    original = p.store.publish_bytes(LOGICAL_REF, TEST_BYTES) if operation == "read_existing" else None

    def interrupt_after_first_block():
        if p.checks.dependencies != 3:
            return
        if interruption == "cancel":
            p.cancel.set()
        elif interruption == "deadline":
            p.clock.now = 20.0
        else:
            raise PermissionError("原许可已失效")

    p.checks.on_check = interrupt_after_first_block
    error = {
        "cancel": GrantedCommandCancelled,
        "deadline": GrantedCommandTimeout,
        "grant_lost": PermissionError,
    }[interruption]

    with pytest.raises(error):
        p.stage._publish_render_artifact(LOGICAL_REF, p.source, p.context)

    assert p.source.read_bytes() == TEST_BYTES
    assert p.checks.resource_samples == 1
    if original is None:
        with pytest.raises(FileNotFoundError):
            p.store.resolve_file(LOGICAL_REF)
    else:
        assert p.store.describe(LOGICAL_REF) == original


def test_readback_rejects_same_size_replacement_instead_of_accepting_old_bytes(publication):
    p = publication
    p.store.publish_bytes(LOGICAL_REF, TEST_BYTES)
    target = p.store.resolve_file(LOGICAL_REF)
    replacement = p.source.with_name("other.mp4")
    replacement.write_bytes(b"b" * len(TEST_BYTES))

    def replace_after_first_block():
        if p.checks.dependencies == 3:
            replacement.replace(target)

    p.checks.on_check = replace_after_first_block

    with pytest.raises(OSError, match="在回读期间已变化"):
        p.stage._describe_render_artifact(LOGICAL_REF, p.context)

    assert p.store.resolve_file(LOGICAL_REF).read_bytes() == b"b" * len(TEST_BYTES)


def test_readback_rechecks_deadline_after_final_resource_sample(publication, monkeypatch):
    p = publication
    p.store.publish_bytes(LOGICAL_REF, TEST_BYTES)
    assert_grant = p.context.scheduler.assert_grant

    def slow_final_sample(grant):
        assert_grant(grant)
        if p.checks.resource_samples == 2:
            p.clock.now = 20.0

    monkeypatch.setattr(p.context.scheduler, "assert_grant", slow_final_sample)

    with pytest.raises(GrantedCommandTimeout):
        p.stage._describe_render_artifact(LOGICAL_REF, p.context)


def test_readback_keeps_dependency_captured_before_first_resource_sample(publication, monkeypatch):
    p = publication
    p.store.publish_bytes(LOGICAL_REF, TEST_BYTES)
    version = "original"
    assert_grant = p.context.scheduler.assert_grant

    @contextmanager
    def capture_version(_grant):
        captured = version

        def verify():
            if version != captured:
                raise PermissionError("原时间线版本已变化")

        yield verify

    def change_version_during_first_sample(grant):
        nonlocal version
        assert_grant(grant)
        if p.checks.resource_samples == 1:
            version = "new"

    monkeypatch.setattr(p.context.scheduler, "stream_dependency_check", capture_version)
    monkeypatch.setattr(p.context.scheduler, "assert_grant", change_version_during_first_sample)

    with pytest.raises(PermissionError, match="原时间线版本已变化"):
        p.stage._describe_render_artifact(LOGICAL_REF, p.context)


def test_readback_rejects_same_size_replacement_during_final_resource_sample(publication, monkeypatch):
    p = publication
    p.store.publish_bytes(LOGICAL_REF, TEST_BYTES)
    target = p.store.resolve_file(LOGICAL_REF)
    replacement = p.source.with_name("replacement.mp4")
    replacement.write_bytes(b"b" * len(TEST_BYTES))
    assert_grant = p.context.scheduler.assert_grant

    def replace_during_final_sample(grant):
        assert_grant(grant)
        if p.checks.resource_samples == 2:
            replacement.replace(target)

    monkeypatch.setattr(p.context.scheduler, "assert_grant", replace_during_final_sample)

    with pytest.raises(OSError, match="在回读期间已变化"):
        p.stage._describe_render_artifact(LOGICAL_REF, p.context)

    assert target.read_bytes() == b"b" * len(TEST_BYTES)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX pipe substitution")
def test_readback_rejects_pipe_substituted_at_open(publication, monkeypatch):
    p = publication
    p.store.publish_bytes(LOGICAL_REF, TEST_BYTES)
    target = p.store.resolve_file(LOGICAL_REF)
    original_open = os.open

    def replace_at_open(path, flags, *args, **kwargs):
        if path == target:
            target.unlink()
            os.mkfifo(target)
            assert flags & os.O_NONBLOCK
        return original_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", replace_at_open)

    with pytest.raises(OSError, match="在回读前已变化"):
        p.stage._describe_render_artifact(LOGICAL_REF, p.context)
