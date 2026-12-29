"""Real FFmpeg output and device denial for a mixed-aspect, mixed-rate source task."""
from dataclasses import asdict, replace
from datetime import datetime, timezone
from fractions import Fraction
from hashlib import sha256
import json
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest

import app.main as main
from app.artifact_store import ArtifactStore
from app.assistant.source_task_binding import SourceTaskBinding
from app.conversation_repository import ConversationRepository
from app.creation.render_result_provenance import rendered_version_provenance
from app.creation.source_task_use_case import EvidenceCut, EvidenceSourceTaskCommand, SourceTaskUseCase
from app.creation_execution import CreationJobUnitExecutor, submit_creation_stage
from app.host_resource_probes import CpuRenderBudget, HostBudget, HostResourceDecision, HostResourceProbe
from app.materials.contracts import MaterialAsset, MaterialSegment
from app.video_jobs import VideoJobRunner
from test_creation_execution import _render_version_fixture
from test_host_resource_probes import _render_budget
from tests.host_memory_boundary import IsolatedMemoryMonitor


SOURCES = (
    ('landscape', 'red', '192x108', '24'),
    ('portrait', 'lime', '108x192', '30000/1001'),
    ('square', 'blue', '120x120', '60'),
)
CUT_ENDS_MS = (470, 540, 590)


class _PortableRenderProbe(HostResourceProbe):
    def admit(self, request):
        if self.budget.cpu_render.exceeds_picture_limits(request.resources, request.resources["timeout_seconds"]):
            return HostResourceDecision(False, dict(request.resources), {}, "declared_resources_exceed_budget")
        return HostResourceDecision(True, dict(request.resources), {}, None)

    def continue_unit(self, grant):
        return True

    def released(self, grant):
        return True

    def scene_runtime_limits(self, grant, *, purpose=None):
        # Keep the grant's process and memory limits without Darwin scheduling.
        limits = super().scene_runtime_limits(grant, purpose=purpose)
        return replace(limits, cpu_policy=None) if limits is not None else None


def ffmpeg(*arguments):
    return subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', *arguments],
                          check=True, capture_output=True, timeout=20).stdout


def material(repo, actor, name, color, size, rate):
    path = repo.video_library_path / f'{name}.mp4'
    ffmpeg('-f', 'lavfi', '-i', f'color={color}:s={size}:r={rate}:d=1', '-c:v', 'libx264',
           '-threads', '1', '-pix_fmt', 'yuv420p', str(path))
    file = path.stat()
    segment = MaterialSegment(f'{name}-segment', name, 0, .9, description='synthetic camera', review_status='approved')
    asset = repo._save_asset(MaterialAsset(name, 'local', path.name, str(path), file.st_size,
        datetime.fromtimestamp(file.st_mtime, timezone.utc), duration_seconds=1, usage_role='b_roll',
        analysis_status='ready', review_status='approved', owner_user_id=actor.member_id, segments=[segment]))
    with repo.connection_factory() as conn:
        repo._claim_workspace_media_reference(conn, workspace_id='local',
            reference=repo.workspace_media_reference_for_asset('local', asset.id, connection=conn))
    return asset


def adopt_mixed_timeline(repo, actor, owner, aspect):
    assets = [material(repo, actor, *source) for source in SOURCES]
    command = EvidenceSourceTaskCommand(str(uuid4()), 'Synthetic mixed camera test', aspect,
        tuple(EvidenceCut(asset.id, asset.updated_at, asset.segments[0].id, 1, 0, end, False, 'Synthetic test shot')
              for asset, end in zip(assets, CUT_ENDS_MS, strict=True)), delivery_intent='render_adopted')
    conversations = ConversationRepository(repo.database_path)
    chat = conversations.create('local', actor.member_id, 'home', 'mixed-canvas')
    text = '按原画幅适配三段测试画面，制作静音成片。'
    draft = conversations.save_draft(chat['id'], 'local', actor.member_id, text, 0)
    turn, _ = conversations.create_turn_idempotent(chat['id'], 'local', actor.member_id, text,
        str(uuid4()), draft['draft_version'], request_context={'kind': 'home', 'target_snapshot': {}})
    conversations.record_input_understanding(chat['id'], 'local', actor.member_id, turn['id'], None,
        kind='adoption', summary=text, target_refs=[])
    payload = json.loads(json.dumps(asdict(command), default=lambda value: value.isoformat()))
    source, guard = SourceTaskBinding(conversations).prepare(turn['id'], None, actor, command.request_id, payload)
    return SourceTaskUseCase(repo, owner.verify_identity).create_evidence_cut(command, actor, source=source, write_guard=guard)


def probe_output(output):
    return json.loads(subprocess.run(['ffprobe', '-v', 'error', '-show_streams', '-show_format', '-show_frames',
        '-of', 'json', str(output)], check=True, capture_output=True, text=True, timeout=15).stdout)


def check_decoded_picture(output, size):
    # Decode the whole output and sample both sides of each cut plus a point near each canvas edge.
    width, height = size
    pixels = ffmpeg('-xerror', '-threads', '1', '-i', str(output), '-filter_threads', '1',
        '-vf', 'scale=48:48', '-pix_fmt', 'rgb24', '-c:v', 'rawvideo', '-threads:v', '1', '-f', 'rawvideo', '-')
    stride = 48 * 48 * 3
    assert len(pixels) == 48 * stride

    def rgb(frame, x, y):
        offset = stride * frame + 3 * (48 * y + x)
        return list(pixels[offset:offset+3])

    # At 30fps, the adopted absolute boundaries .470 and 1.010 become frames 14 and 30.
    boundary_samples = {}
    for frame, channel in ((0, 0), (13, 0), (14, 1), (29, 1), (30, 2), (47, 2)):
        center = rgb(frame, 24, 24)
        assert center[channel] > 170 and all(value < 45 for index, value in enumerate(center) if index != channel), (frame, center)
        boundary_samples[frame] = center
    for frame, source_size in ((5, (192, 108)), (20, (108, 192)), (35, (120, 120))):
        source_width, source_height = source_size
        ratio_order = source_width * height - source_height * width
        corner = rgb(frame, 3, 3)
        if ratio_order:
            assert max(corner) < 35, (frame, corner)
            mid_edge = rgb(frame, 24, 3) if ratio_order < 0 else rgb(frame, 3, 24)
            assert max(mid_edge) > 150, (frame, mid_edge)
        else:
            assert max(corner) > 150, (frame, corner)
    return boundary_samples


@pytest.mark.skipif(not shutil.which('ffmpeg') or not shutil.which('ffprobe'), reason='real media tools required')
@pytest.mark.parametrize('aspect,canvas,profile_size,rejection', [
    pytest.param('9:16', (1080, 1920), (1920, 1080), None, id='portrait-under-landscape-profile'),
    pytest.param('16:9', (1920, 1080), (1080, 1920), None, id='landscape-under-portrait-profile'),
    pytest.param('9:16', (1080, 1920), (1080, 1920), None, id='portrait-matching-profile'),
    pytest.param('16:9', (1920, 1080), (1920, 1080), None, id='landscape-matching-profile'),
    pytest.param('1:1', (1080, 1080), (1920, 1080), None, id='square'),
    pytest.param('1:1', (1080, 1080), (1920, 1080), 'pixels', id='reject-over-pixel-budget'),
    pytest.param('16:9', (1920, 1080), (1800, 1080), 'edge', id='reject-over-long-edge'),
])
def test_mixed_canvas_through_formal_render(tmp_path, monkeypatch, record_property, aspect, canvas, profile_size, rejection):
    repo, _, _, _, actor, execution, owner, scheduler, _, members = _render_version_fixture(tmp_path, source_seconds=1)
    store = ArtifactStore(tmp_path / 'artifacts')
    monkeypatch.setattr(main, 'production_repo', repo)
    monkeypatch.setattr(main, 'local_members_service', members)
    monkeypatch.setattr(main, 'artifact_store', store)
    monkeypatch.setattr(main, 'video_job_runner', VideoJobRunner(repo.job_records))
    monkeypatch.setattr(main, 'settings', replace(main.settings, video_output_path=str(tmp_path/'outputs'),
        video_inbox_path=str(tmp_path/'library'), temporary_root_path=str(tmp_path/'temporary')))
    total = sum(CUT_ENDS_MS) / 1000
    pixel_seconds = int(canvas[0] * canvas[1] * total)
    render_budget = CpuRenderBudget(10, pixel_seconds - 1 if rejection == 'pixels' else pixel_seconds,
        *profile_size, 8_000_000, 4, 0, 8_000_000, 1, 60, 512*1024**2, 64*1024**2, 16,
        running_cpu_policy=_render_budget().running_cpu_policy)
    scheduler.resources = (HostResourceProbe if sys.platform == "darwin" else _PortableRenderProbe)(
        repo.database_path, disk_paths=(tmp_path,),
        budget=HostBudget(100, 1, 2**63, 0, 2**63, 8_000_000, sample_seconds=.01, cpu_render=render_budget),
        memory_monitor=IsolatedMemoryMonitor())
    try:
        receipt = adopt_mixed_timeline(repo, actor, owner, aspect)
        task_id = receipt['task_id']
        snapshot = repo.execution_inputs.read_creation_execution_snapshot('local', task_id)
        job = execution.start('local', task_id, None, snapshot.input_digest, actor=actor)
        request_id = submit_creation_stage(execution, scheduler, job, actor)
        queued = scheduler._get(request_id)
        assert (queued.resources['width_px'], queued.resources['height_px']) == canvas
        assert queued.resources['duration_seconds'] == pytest.approx(total)
        assert queued.resources['clip_count'] == 3 and queued.resources['video_only']
        decision = scheduler.resources.admit(queued)
        if rejection:
            assert decision.verdict is False, decision
            assert 'declared_resources_exceed_budget' in json.dumps(decision.diagnostic_payload())
            assert scheduler.pick_and_grant() is None
            assert not repo.task_records.get_creation_task('local', task_id).output_ready
            assert not any((tmp_path / 'artifacts').rglob('*.mp4'))
            record_property('mixed_canvas_rejection', json.dumps({'request':request_id, 'canvas':canvas,
                'pixel_seconds':pixel_seconds, 'ceiling':render_budget.max_pixel_seconds,
                'profile_size':profile_size, 'over_limit':rejection,
                'reason':'declared_resources_exceed_budget', 'grant':None, 'output':None}))
            return
        assert decision.verdict is not False, decision.diagnostic_payload()
        deadline = time.monotonic() + scheduler.resources.io_window_seconds + 3
        grant = scheduler.pick_and_grant()
        while grant is None and time.monotonic() < deadline:
            time.sleep(.1)
            grant = scheduler.pick_and_grant()
        assert grant is not None and grant.request_id == request_id
        executor = CreationJobUnitExecutor(repo,
            render_action=lambda w,t,context: main._render_creation_task_montage_for_workspace(w,t,render_context=context),
            render_is_valid=lambda w,t,context: main._creation_render_is_valid(w,t,render_context=context))
        executor.execute(grant, scheduler)
        scheduler.assert_released(grant)
        finished = repo.job_records.get_job_run('local', job.id)
        assert finished.status == 'succeeded', finished.failure_reason
        task = repo.task_records.get_creation_task('local', task_id)
        assert task.output_ready
        version = repo.timeline_records.get_timeline_version('local', task.current_timeline_version_id)
        assert version.parent_version_id == receipt['timeline_version_id']
        assert rendered_version_provenance(repo, version)['job_id'] == job.id
        montage = repo.get_creation_task_montage_plan('local', task_id)
        assert montage['aspect_ratio'] == aspect and montage['duration_seconds'] == pytest.approx(total)
        assert [clip['asset_id'] for clip in montage['clips']] == [source[0] for source in SOURCES]
        output = store.resolve_file(montage['output_path'])
        artifact, = [record for record in repo.execution_records.list_artifact_records('local', task_id)
                     if record.kind == 'rendered_video']
        digest = sha256(output.read_bytes()).hexdigest()
        assert artifact.sha256 == digest and artifact.logical_ref == montage['output_path']
        facts = probe_output(output)
        video, = facts['streams']
        assert video['codec_type'] == 'video' and video['codec_name'] == 'h264'
        assert (video['width'],video['height']) == canvas
        assert Fraction(video['avg_frame_rate']) == 30
        assert float(facts['format']['duration']) == pytest.approx(total, abs=.001)
        clock = [int(frame['best_effort_timestamp']) * Fraction(video['time_base']) for frame in facts['frames']]
        assert clock == [Fraction(frame, 30) for frame in range(48)]
        samples = check_decoded_picture(output, canvas)
        record_property('mixed_canvas_result', json.dumps({'aspect':aspect,'width':canvas[0], 'height':canvas[1],
            'duration':total, 'frames':len(clock), 'fps':30, 'silent':True, 'job':job.id, 'request':request_id,
            'rgb':samples, 'sha256':digest}))
    finally:
        scheduler.close()


def test_portable_render_probe_admits_linux_canvas_rejects_limits_and_keeps_runtime_caps(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    probe_class = HostResourceProbe if sys.platform == "darwin" else _PortableRenderProbe
    assert probe_class is _PortableRenderProbe
    total = sum(CUT_ENDS_MS) / 1000

    def probe_for(profile_size, pixel_seconds):
        budget = CpuRenderBudget(10, pixel_seconds, *profile_size, 8_000_000, 4, 0, 8_000_000,
            1, 60, 512*1024**2, 64*1024**2, 16, running_cpu_policy=_render_budget().running_cpu_policy)
        probe = probe_class(tmp_path / "studio.sqlite", disk_paths=(tmp_path,),
            budget=HostBudget(100, 1, 2**63, 0, 2**63, 8_000_000, sample_seconds=.01, cpu_render=budget),
            memory_monitor=IsolatedMemoryMonitor())
        return probe, budget

    def resources_for(canvas):
        return dict(kind="creation_render", execution_mode="cpu_ffmpeg", duration_seconds=total,
            width_px=canvas[0], height_px=canvas[1], max_output_bytes=8_000_000, threads=1,
            timeout_seconds=60, video_only=True, input_bytes=10_000, clip_count=3, overlay_count=0)

    canvas, profile_size = (1080, 1920), (1920, 1080)
    probe, budget = probe_for(profile_size, int(canvas[0] * canvas[1] * total))
    allowed = resources_for(canvas)
    decision = probe.admit(SimpleNamespace(resources=allowed))
    assert decision == HostResourceDecision(True, allowed, {}, None)
    assert decision.declared is not allowed
    assert probe.continue_unit(SimpleNamespace()) is True
    assert probe.released(SimpleNamespace()) is True
    monkeypatch.setattr(probe, "_grant_resources", lambda _grant: allowed)
    limits = probe.scene_runtime_limits(SimpleNamespace())
    assert limits.max_process_rss_bytes == budget.additional_memory_bytes == 512*1024**2
    assert limits.max_process_threads == budget.max_process_threads == 16
    assert limits.min_host_available_memory_bytes == 1
    assert limits.sample_seconds == .01
    assert limits.collect_cpu is True
    assert limits.cpu_policy is None

    long_edge, _ = probe_for((1800, 1080), int(1920 * 1080 * total))
    rejected_edge = long_edge.admit(SimpleNamespace(resources=resources_for((1920, 1080))))
    assert rejected_edge.verdict is False
    assert rejected_edge.reason == "declared_resources_exceed_budget"
    assert "declared_resources_exceed_budget" in json.dumps(rejected_edge.diagnostic_payload())
    square = (1080, 1080)
    pixels, _ = probe_for(profile_size, int(square[0] * square[1] * total) - 1)
    rejected_pixels = pixels.admit(SimpleNamespace(resources=resources_for(square)))
    assert rejected_pixels.verdict is False
    assert rejected_pixels.reason == "declared_resources_exceed_budget"
    assert "declared_resources_exceed_budget" in json.dumps(rejected_pixels.diagnostic_payload())
