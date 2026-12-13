import hashlib
import os
import errno
from pathlib import Path

import pytest

from app.artifact_store import ArtifactStore


class Cancelled(RuntimeError):
    pass


def test_declared_temporary_path_is_the_actual_link_source(tmp_path, monkeypatch):
    root = tmp_path / "store"
    store = ArtifactStore(root)
    source = tmp_path / "source"
    source.write_bytes(b"packet-copy-result")
    temporary = root / "sealed.tmp"
    observed = []
    original_link = os.link

    def link(src, dst, **kwargs):
        assert src == temporary
        assert src.read_bytes() == source.read_bytes()
        original_link(src, dst, **kwargs)
        assert src.stat().st_ino == dst.stat().st_ino
        observed.append(dst)

    monkeypatch.setattr(os, "link", link)
    result = store.publish_file("final/result.mp4", source, temporary_path=temporary,
                                check=lambda: None)
    assert observed == [root / "final/result.mp4"]
    assert result.sha256 == hashlib.sha256(source.read_bytes()).hexdigest()
    assert result.size_bytes == source.stat().st_size
    assert not temporary.exists()
    assert sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()) == ["final/result.mp4"]


@pytest.mark.parametrize('retain_failed', [False, True])
def test_copy_cancellation_preserves_metering_or_cleans_generic_copy_without_publishing(tmp_path, retain_failed):
    store = ArtifactStore(tmp_path / "store")
    source = tmp_path / "source"
    source.write_bytes(b"x" * (2 * 1024 * 1024))
    temporary = tmp_path / "store/sealed.tmp"

    def check():
        if temporary.exists() and temporary.stat().st_size >= 1024 * 1024:
            raise Cancelled()

    with pytest.raises(Cancelled):
        store.publish_file("result", source, temporary_path=temporary, check=check,
                           retain_failed_temporary=retain_failed)
    if retain_failed:
        assert temporary.read_bytes() == b'x' * (1024 * 1024)
        with pytest.raises(FileExistsError):
            store.publish_file("result", source, temporary_path=temporary, retain_failed_temporary=True)
    else:
        assert not temporary.exists()
    assert not (tmp_path / "store/result").exists()


@pytest.mark.parametrize("phase", ["hash", "commit"])
def test_hash_and_commit_remain_cancellable(tmp_path, monkeypatch, phase):
    store = ArtifactStore(tmp_path / "store")
    temporary = tmp_path / "store/sealed.tmp"
    original_describe = store._describe_stream
    state = {"hashing": False, "finished_hash": False, "hash_checks": 0}

    def describe(*args):
        state["hashing"] = True
        result = original_describe(*args)
        state["hashing"] = False
        state["finished_hash"] = True
        return result

    def check():
        if state["hashing"]:
            state["hash_checks"] += 1
            if phase == "hash" and state["hash_checks"] == 2:
                raise Cancelled()
        if phase == "commit" and state["finished_hash"]:
            raise Cancelled()

    monkeypatch.setattr(store, "_describe_stream", describe)
    with pytest.raises(Cancelled):
        store.publish("result", lambda f: f.write(b"x" * (2 * 1024 * 1024)),
                      temporary_path=temporary, check=check)
    assert not temporary.exists()
    assert not (tmp_path / "store/result").exists()


@pytest.mark.parametrize("existing_kind", ["file", "symlink"])
def test_explicit_temporary_never_overwrites_existing_path(tmp_path, existing_kind):
    store = ArtifactStore(tmp_path / "store")
    original = tmp_path / "original"
    original.write_bytes(b"preserve")
    temporary = tmp_path / "store/sealed.tmp"
    if existing_kind == "symlink":
        temporary.symlink_to(original)
    else:
        temporary.write_bytes(b"preserve")
    with pytest.raises(FileExistsError):
        store.publish("result", lambda f: f.write(b"new"), temporary_path=temporary)
    assert temporary.read_bytes() == original.read_bytes() == b"preserve"
    assert not (tmp_path / "store/result").exists()


def test_explicit_temporary_rejects_outside_and_symlinked_parent(tmp_path):
    root = tmp_path / "store"
    store = ArtifactStore(root)
    (root / "real").mkdir()
    (root / "alias").symlink_to(root / "real", target_is_directory=True)
    for temporary in (tmp_path / "outside.tmp", root / "alias/sealed.tmp"):
        with pytest.raises(ValueError):
            store.publish("result", lambda f: f.write(b"new"), temporary_path=temporary)
        assert not temporary.exists()
    with pytest.raises(ValueError):
        store.publish("alias/new/result", lambda f: f.write(b"new"),
                      temporary_path=root / "sealed.tmp")
    assert not (root / "real/new").exists()


def test_same_content_replays_and_different_content_preserves_immutable_target(tmp_path):
    store = ArtifactStore(tmp_path / "store")
    original = store.publish_bytes("result", b"original")
    temporary = tmp_path / "store/sealed.tmp"
    assert store.publish("result", lambda f: f.write(b"original"), temporary_path=temporary) == original
    with pytest.raises(FileExistsError, match="不同内容"):
        store.publish("result", lambda f: f.write(b"changed"), temporary_path=temporary)
    assert store.resolve_file("result").read_bytes() == b"original"
    assert not temporary.exists()


def test_root_replacement_receives_neither_publication_nor_cleanup(tmp_path):
    root = tmp_path / "store"
    store = ArtifactStore(root)
    temporary = root / "sealed.tmp"
    displaced = tmp_path / "displaced"

    def write(target):
        target.write(b"original")
        root.rename(displaced)
        root.mkdir()
        temporary.write_bytes(b"replacement")

    with pytest.raises(OSError, match="断开或被替换"):
        store.publish("result", write, temporary_path=temporary)
    assert temporary.read_bytes() == b"replacement"
    assert (displaced / "sealed.tmp").read_bytes() == b"original"
    assert not (root / "result").exists()


def test_temporary_replacement_is_not_removed_as_own_cleanup(tmp_path):
    root = tmp_path / "store"
    store = ArtifactStore(root)
    temporary = root / "sealed.tmp"

    def write(target):
        target.write(b"original")
        temporary.rename(root / "original.tmp")
        temporary.write_bytes(b"replacement")

    with pytest.raises(OSError, match="临时文件已被替换"):
        store.publish("result", write, temporary_path=temporary)
    assert temporary.read_bytes() == b"replacement"
    assert (root / "original.tmp").read_bytes() == b"original"
    assert not (root / "result").exists()


def test_identity_read_failure_closes_created_descriptor_without_unproven_cleanup(tmp_path, monkeypatch):
    root = tmp_path / "store"
    store = ArtifactStore(root)
    temporary = root / "sealed.tmp"
    original_open, original_stat = os.open, Path.stat
    opened = []

    def open_and_replace(path, *args, **kwargs):
        descriptor = original_open(path, *args, **kwargs)
        if Path(path) == temporary:
            opened.append(descriptor)
            temporary.rename(root / "original.tmp")
            temporary.write_bytes(b"someone else's file")
        return descriptor

    def fail_parent_identity(path, *args, **kwargs):
        if opened and path == temporary.parent:
            raise OSError(errno.EIO, "parent identity unavailable")
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", open_and_replace)
    monkeypatch.setattr(Path, "stat", fail_parent_identity)
    with pytest.raises(OSError, match="parent identity unavailable"):
        store.publish("result", lambda f: pytest.fail("writer must not run"), temporary_path=temporary)
    assert len(opened) == 1
    with pytest.raises(OSError) as closed:
        os.fstat(opened[0])
    assert closed.value.errno == errno.EBADF
    assert temporary.read_bytes() == b"someone else's file"
    assert (root / "original.tmp").read_bytes() == b""
    assert not (root / "result").exists()


@pytest.mark.skipif(os.name != "posix", reason="Same-volume POSIX publication")
def test_staged_publication_consumes_only_the_verified_inode(tmp_path):
    store = ArtifactStore(tmp_path / "out")
    staging = tmp_path / "staged.mp4"
    payload = b"verified picture data"
    staging.write_bytes(payload)
    original = staging.stat()
    published = store.publish_staged_file("job/out.mp4", staging, check=lambda: None)
    target = store.resolve_file(published.logical_ref)
    assert os.path.samestat(original, target.stat()) and not staging.exists()
    assert target.stat().st_nlink == 1 and target.stat().st_mode & 0o777 == 0o600
    assert published.sha256 == hashlib.sha256(payload).hexdigest()
    staging.write_bytes(b"new output")
    with pytest.raises(FileExistsError):
        store.publish_staged_file("job/out.mp4", staging, check=lambda: None)
    assert staging.read_bytes() == b"new output" and target.read_bytes() == payload


@pytest.mark.skipif(os.name != "posix", reason="Same-volume POSIX publication")
@pytest.mark.parametrize("attack", ["replace", "alias", "cancel"])
def test_staged_publication_preserves_unowned_files_on_interruption(tmp_path, attack):
    store = ArtifactStore(tmp_path / "out")
    staging = tmp_path / "staged.mp4"
    staging.write_bytes(b"original")
    other = tmp_path / "other.mp4"
    other.write_bytes(b"unrelated")

    def interrupt():
        if attack == "cancel":
            raise Cancelled()
        if attack == "alias":
            os.link(staging, tmp_path / "alias")
        else:
            os.replace(other, staging)

    with pytest.raises(Cancelled if attack == "cancel" else OSError):
        store.publish_staged_file("output.mp4", staging, check=interrupt)
    assert staging.read_bytes() == (b"unrelated" if attack == "replace" else b"original")
    assert not (store.storage_root / "output.mp4").exists()


@pytest.mark.skipif(os.name != "posix", reason="Directory-relative cleanup")
def test_staged_cleanup_cannot_unlink_another_directorys_file(tmp_path, monkeypatch):
    store = ArtifactStore(tmp_path / "out")
    work = tmp_path / "work"
    work.mkdir()
    staging = work / "output.mp4"
    staging.write_bytes(b"original")
    unlink = os.unlink

    def replace_directory(path, **kwargs):
        work.rename(tmp_path / "old")
        work.mkdir()
        staging.write_bytes(b"independent")
        return unlink(path, **kwargs)

    with monkeypatch.context() as swap:
        swap.setattr(os, "unlink", replace_directory)
        store.publish_staged_file("result.mp4", staging, check=lambda: None)
    assert staging.read_bytes() == b"independent"
    assert store.resolve_file("result.mp4").read_bytes() == b"original"


@pytest.mark.skipif(os.name != "posix", reason="Same-volume POSIX publication")
def test_staged_publication_rejects_same_size_write_after_hash(tmp_path, monkeypatch):
    store = ArtifactStore(tmp_path / "out")
    staging = tmp_path / "staged.mp4"
    staging.write_bytes(b"original")
    before = staging.stat()
    link = store._link_staged_file

    def rewrite(src, dst, parent, sealed):
        staging.write_bytes(b"modified")
        os.utime(staging, ns=(before.st_atime_ns, before.st_mtime_ns))
        link(src, dst, parent, sealed)

    monkeypatch.setattr(store, "_link_staged_file", rewrite)
    with pytest.raises(OSError, match="文件身份不一致"):
        store.publish_staged_file("result.mp4", staging, check=lambda: None)
    assert staging.read_bytes() == b"modified"
    assert not (store.storage_root / "result.mp4").exists()


@pytest.mark.skipif(os.name != "posix", reason="Same-volume POSIX publication")
@pytest.mark.parametrize("failure", ["revoked", "cancelled", "pressure", "before_link", None])
def test_staged_digest_keeps_live_checks_and_final_gate(tmp_path, monkeypatch, failure):
    from contextlib import contextmanager
    from types import SimpleNamespace

    from app.creation import staged_publication

    store = ArtifactStore(tmp_path / "artifacts")
    source = tmp_path / "stage.mp4"
    data = b"a" * (2 * 1024 * 1024 + 7)
    source.write_bytes(data)
    target = store.storage_root / "out.mp4"
    staged = staged_publication.StagedPublication(
        {"staging": source, "published": tmp_path / "copying"}, target, with_manifest=False)
    blocks = []
    boundaries = []
    closed = False
    monkeypatch.setattr(staged_publication, "time", SimpleNamespace(
        monotonic=lambda: 1.0 if failure == "pressure" and blocks else 0.0))

    @contextmanager
    def monitor(grant):
        nonlocal closed
        assert grant == "original"

        def live():
            blocks.append(True)
            if failure == "revoked" and len(blocks) == 2:
                raise PermissionError("revoked")

        yield live
        closed = True

    def limits():
        if failure == "cancelled" and blocks:
            raise Cancelled()

    def boundary():
        boundaries.append(closed)
        if (failure == "pressure" and blocks and not closed) or (failure == "before_link" and closed):
            raise PermissionError(failure)

    context = SimpleNamespace(grant="original", scheduler=SimpleNamespace(stream_dependency_check=monitor),
                              check=boundary, check_execution_limits=limits)
    if failure:
        with pytest.raises(Cancelled if failure == "cancelled" else PermissionError):
            staged.publish(store, "out.mp4", context)
        assert not target.exists() and source.read_bytes() == data
    else:
        receipt = staged.publish(store, "out.mp4", context)
        assert boundaries == [False, True] and len(blocks) >= 3
        assert receipt.sha256 == hashlib.sha256(data).hexdigest() and target.read_bytes() == data


@pytest.mark.skipif(os.name != "posix", reason="Same-volume POSIX publication")
def test_staged_digest_rejects_new_timeline_during_sync_before_first_read(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace

    from app.creation.staged_publication import StagedPublication

    store = ArtifactStore(tmp_path / "artifacts")
    source = tmp_path / "stage.mp4"
    source.write_bytes(b"old timeline")
    target = store.storage_root / "out.mp4"
    files = {"staging": source, "published": tmp_path / "copying"}
    stage = StagedPublication(files, target, with_manifest=False)
    version = [1]
    monkeypatch.setattr(os, "fsync", lambda fd: version.append(2))
    monkeypatch.setattr(hashlib, "sha256", lambda: SimpleNamespace(
        update=lambda data: pytest.fail("read obsolete bytes")))

    @contextmanager
    def monitor(grant):
        baseline = version[-1]

        def check():
            if version[-1] != baseline:
                raise PermissionError("timeline changed")

        yield check

    context = SimpleNamespace(grant="original", scheduler=SimpleNamespace(stream_dependency_check=monitor),
                              check=lambda: None, check_execution_limits=lambda: None)
    with pytest.raises(PermissionError, match="timeline changed"):
        stage.publish(store, "out.mp4", context)
    assert not target.exists()
