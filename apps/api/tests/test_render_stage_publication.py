"""Single-grant artifact publication with synthetic files and a controlled clock."""
from contextlib import contextmanager
from dataclasses import replace
import os
from threading import Event
from types import SimpleNamespace

import pytest

from app import creation_execution, main
from app.artifact_store import ArtifactStore
from app.creation.render_stage_use_case import RenderStageUseCase
from app.creation_execution import CpuRenderGrantContext, CreationJobUnitExecutor, submit_creation_stage
from app.granted_subprocess import GrantedCommandCancelled, GrantedCommandTimeout
from app.host_resource_probes import HostCapacity
from app.video_jobs import VideoJobRunner
from test_creation_execution import _render_version_fixture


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
    assert actual.published == p.store.describe(LOGICAL_REF)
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


@pytest.mark.parametrize("interleaving", ["replace_video", "reoccupy_staging", "replace_during_registration"])
def test_render_refuses_to_register_changed_pair_and_preserves_files(tmp_path, monkeypatch, interleaving):
    repo, task_id, script_id, digest, actor, execution, _, scheduler, base, _ = _render_version_fixture(tmp_path)
    store = ArtifactStore(tmp_path / "output")
    monkeypatch.setattr(main, "artifact_store", store)
    monkeypatch.setattr(main, "video_job_runner", VideoJobRunner(repo.job_records))
    monkeypatch.setattr(main, "settings", SimpleNamespace(
        video_output_path=str(store.storage_root), video_inbox_path=str(tmp_path / "library"),
        effective_temporary_root_path=tmp_path / "temp", native_portrait_worker_path=None,
    ))
    monkeypatch.setattr(creation_execution, "sample_host_capacity", lambda: HostCapacity(
        cpu_count=8, cpu_threads_ceiling=7, available_memory_bytes=8 * 1024**3, load_avg_1m=0.5,
    ))
    stage = main._render_stage_use_case(repo)
    renders, targets = [], []
    video_bytes = b"owned-preview"
    replacement_bytes = b"other-preview"
    subtitle_bytes = b"owned subtitles"
    assert len(video_bytes) == len(replacement_bytes)

    def synthetic_render(_workspace, plan, _audio, *, job_staging_path, render_context, subtitle_tracks):
        renders.append(job_staging_path)
        (job_staging_path / "preview.mp4").write_bytes(video_bytes)
        (job_staging_path / "subtitles.srt").write_bytes(subtitle_bytes)
        return replace(plan, status="rendered")

    def replace_video(target):
        replacement = tmp_path / "outside-staging.mp4"
        replacement.write_bytes(replacement_bytes)
        replacement.replace(target)

    initial_publish = store.publish_staged_file

    def publish_and_change(logical_ref, source, **kwargs):
        receipt = initial_publish(logical_ref, source, **kwargs)
        target = store.resolve_file(logical_ref)
        targets.append(target)
        if target.name == "subtitles.srt":
            if interleaving == "replace_video":
                replace_video(target.with_name("preview.mp4"))
            elif interleaving == "reoccupy_staging":
                (source.parent / "preview.mp4").write_bytes(replacement_bytes)
        return receipt

    initial_register = repo.execution_records.create_artifact_record

    def register_and_replace(artifact, **kwargs):
        result = initial_register(artifact, **kwargs)
        if interleaving == "replace_during_registration" and artifact.kind == "rendered_video":
            replace_video(store.resolve_file(artifact.logical_ref))
        return result

    def unexpected_media_validation(*args):
        pytest.fail("a conflicted pair cannot reach final media validation")

    monkeypatch.setattr(stage, "render_montage", synthetic_render)
    monkeypatch.setattr(store, "publish_staged_file", publish_and_change)
    monkeypatch.setattr(repo.execution_records, "create_artifact_record", register_and_replace)
    try:
        job = execution.start("local", task_id, script_id, digest, actor=actor)
        request_id = submit_creation_stage(execution, scheduler, job, actor)
        grant = scheduler.pick_and_grant()
        assert grant is not None and grant.request_id == request_id
        executor = CreationJobUnitExecutor(
            repo,
            render_action=lambda w, t, context: stage.render(w, t, render_context=context),
            render_is_valid=unexpected_media_validation,
        )
        executor.execute(grant, scheduler)
        scheduler.assert_released(grant)

        failed = repo.job_records.get_job_run("local", job.id)
        assert failed.status == "failed"
        assert "原暂存文件在登记前已变化" in failed.failure_reason
        assert repo.task_records.get_creation_task("local", task_id).current_timeline_version_id == base.id
        assert not [
            artifact for artifact in repo.execution_records.list_artifact_records("local", task_id)
            if artifact.kind in {"rendered_video", "subtitle_track"}
        ]
        staged_path, = renders
        video, subtitles = targets
        assert subtitles.read_bytes() == subtitle_bytes
        if interleaving == "reoccupy_staging":
            assert video.read_bytes() == video_bytes
            assert (staged_path / "preview.mp4").read_bytes() == replacement_bytes
        else:
            assert video.read_bytes() == replacement_bytes
            assert not staged_path.exists()
    finally:
        scheduler.close()


@pytest.mark.parametrize("race", ["before_move", "before_unlink", "none"])
def test_render_cleanup_never_unlinks_a_reoccupied_mix_name(tmp_path, monkeypatch, race):
    import os
    from app.creation.render_stage_use_case import _file_revision, _render_staging_directory

    rename, unlink = os.rename, os.unlink
    with _render_staging_directory(tmp_path, 'job-') as (path, owned):
        mix = path / 'timeline-mix.wav'
        mix.write_bytes(b'owned')
        owned[mix.name] = _file_revision(mix.lstat())
        other = tmp_path / 'other.wav'
        other.write_bytes(b'other')

        def move(src, dst, **kwargs):
            if race == 'before_move':
                other.replace(mix)
            return rename(src, dst, **kwargs)

        def remove(name, **kwargs):
            if race == 'before_unlink':
                other.replace(mix)
            return unlink(name, **kwargs)

        monkeypatch.setattr(os, 'rename', move)
        monkeypatch.setattr(os, 'unlink', remove)
    if race == 'none':
        assert not path.exists()
    else:
        assert [p.read_bytes() for p in path.rglob('*') if p.is_file()] == [b'other']
