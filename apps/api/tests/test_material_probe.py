from __future__ import annotations

import json
import hashlib
import os
import shlex
import shutil
import sqlite3
import subprocess
import threading
import time
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.host_memory_boundary import IsolatedMemoryMonitor

from app.device_scheduler import (
    DeviceScheduler, ProcessIdentity, SchedulePolicy, SubmissionIntent, VerifiedWork,
)
from app.material_ingestion import (
    MaterialHashOwnerVerifier, MaterialHashServiceActor, MaterialHashUnitExecutor,
    MaterialIngestionService,
)
from app.material_probe import (
    MaterialProbeFacts, MAX_PROBE_OUTPUT_BYTES, parse_ffprobe_output,
    probe_checkpoint_needs_rate_refresh,
)
from app.material_probe import MaterialProbeDependency, material_probe_unit_key
from app.production import ProductionRepository


def probe_payload(*, duration: str = "3.250", video: bool = True) -> bytes:
    streams = [{
        "index": 0, "codec_type": "video", "codec_name": "h264",
        "width": 640, "height": 360, "duration": "3.25",
        "sample_aspect_ratio": "1:1",
        "avg_frame_rate": "30000/1001", "r_frame_rate": "30000/1001",
    }] if video else []
    streams.append({
        "index": 1, "codec_type": "audio", "codec_name": "aac",
        "sample_rate": "48000", "duration": "3.25",
    })
    return json.dumps({
        "format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": duration},
        "streams": streams,
    }).encode()


def test_probe_parser_keeps_typed_media_facts_and_ignores_extra_metadata() -> None:
    facts = parse_ffprobe_output(probe_payload())
    assert facts.duration_seconds == 3.25
    assert facts.format_name.startswith("mov,mp4")
    assert [(item.kind, item.codec) for item in facts.streams] == [
        ("video", "h264"), ("audio", "aac"),
    ]
    assert facts.streams[0].width == 640 and facts.streams[0].height == 360
    assert facts.streams[0].avg_frame_rate_fps == 29.97
    assert facts.streams[0].r_frame_rate_fps == 29.97
    assert facts.streams[1].sample_rate == 48000
    assert json.loads(facts.checkpoint_json())["duration_seconds"] == 3.25
    assert MaterialProbeFacts.from_checkpoint_json(facts.checkpoint_json()) == facts


def test_probe_parser_falls_back_to_stream_duration_but_rejects_audio_only() -> None:
    assert parse_ffprobe_output(probe_payload(duration="N/A")).duration_seconds == 3.25
    with pytest.raises(ValueError, match="视频流"):
        parse_ffprobe_output(probe_payload(video=False))


def test_probe_parser_marks_unknown_or_variable_reported_rate_unavailable() -> None:
    payload = json.loads(probe_payload())
    payload["streams"][0]["avg_frame_rate"] = "0/0"
    payload["streams"][0]["r_frame_rate"] = "5/1"
    stream = parse_ffprobe_output(json.dumps(payload).encode()).streams[0]
    assert stream.avg_frame_rate_fps is None
    assert stream.r_frame_rate_fps == 5.0
    assert not probe_checkpoint_needs_rate_refresh(
        parse_ffprobe_output(json.dumps(payload).encode()).checkpoint_json()
    )


def test_probe_display_preserves_exact_sar_and_unknown_orientation() -> None:
    payload = json.loads(probe_payload())
    stream = payload["streams"][0]
    stream["sample_aspect_ratio"] = "2:3"
    parsed = parse_ffprobe_output(json.dumps(payload).encode()).streams[0]
    assert parsed.display_size == (Fraction(1280, 3), 360)
    for orientation in (
        {"tags": {"rotate": "90"}},
        {"side_data_list": [{"side_data_type": "Display Matrix", "rotation": 90}]},
        {"side_data_list": [{"side_data_type": "Display Matrix", "rotation": 90,
                            "displaymatrix": "00000000: 0 -65536 0\n00000001: 32768 0 0\n00000002: 0 0 1073741824"}]},
    ):
        modified = {**payload, "streams": [{**stream, **orientation}]}
        parsed = parse_ffprobe_output(json.dumps(modified).encode()).streams[0]
        assert parsed.sample_aspect_ratio == (2, 3)
        assert parsed.rotation_degrees is None and parsed.display_size is None
    stream["sample_aspect_ratio"] = "0:1"
    parsed = parse_ffprobe_output(json.dumps(payload).encode()).streams[0]
    assert parsed.rotation_degrees == 0 and parsed.display_size is None


def test_probe_parser_rejects_malformed_unbounded_or_invalid_duration() -> None:
    with pytest.raises(ValueError, match="JSON"):
        parse_ffprobe_output(b"{broken")
    with pytest.raises(ValueError, match="上限"):
        parse_ffprobe_output(b" " * (MAX_PROBE_OUTPUT_BYTES + 1))
    with pytest.raises(ValueError, match="时长"):
        payload = json.loads(probe_payload(duration="NaN"))
        payload["streams"][0].pop("duration")
        payload["streams"][1].pop("duration")
        parse_ffprobe_output(json.dumps(payload).encode())


class _Resources:
    def admit(self, request):
        from app.host_resource_probes import HostResourceDecision
        return HostResourceDecision(True, dict(request.resources), {})

    def continue_unit(self, grant):
        return True

    def released(self, grant):
        return True


class _Processes:
    def current(self):
        return ProcessIdentity(os.getpid(), f"test-{os.getpid()}", "test-boot")

    def children_released(self, children):
        return not children

    def recovery_state(self, holder, children):
        return "released" if not children else "unknown"


class _CheckpointProbeOwner(MaterialHashOwnerVerifier):
    """Test only: allow the metadata checkpoint without launching ffprobe."""

    def check_current(self, request, conn):
        if request.unit_key.startswith(("probe-meta:v1:", "probe-meta:v2:")):
            return self.repository.probe_records.material_probe_source_verdict(
                request.workspace_id, request.owner_id, request.input_digest,
                request.unit_key, conn,
            )
        return super().check_current(request, conn)


@pytest.fixture
def probe_metadata_no_execution(monkeypatch):
    import _media_preview_test_fixtures as media_fixtures

    def forbidden(*_args, **_kwargs):
        raise AssertionError("probe record verification must not execute media, models or drivers")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(media_fixtures, "write_synthetic_video", forbidden)
    monkeypatch.setattr(MaterialIngestionService, "start", forbidden)
    monkeypatch.setattr(MaterialIngestionService, "run_granted_probe", forbidden)
    monkeypatch.setattr(MaterialIngestionService, "run_granted_scene", forbidden)
    monkeypatch.setattr(MaterialHashUnitExecutor, "execute", forbidden)
    assert subprocess.Popen is forbidden
    assert media_fixtures.write_synthetic_video is forbidden
    assert MaterialIngestionService.run_granted_probe is forbidden


def test_old_probe_checkpoint_replays_only_a_v2_probe_for_same_source(tmp_path: Path, probe_metadata_no_execution) -> None:
    library = tmp_path / "library"
    library.mkdir()
    source = library / "clip.mp4"
    source.write_bytes(b"same material source")
    repo = ProductionRepository(tmp_path / "production.sqlite", library)
    repo.material_source_files.bind_material_ingestion("one", expected_directory=str(library))
    scheduler = DeviceScheduler(
        repo.database_path, tmp_path / "device.lock", owners=_CheckpointProbeOwner(repo),
        resources=_Resources(), processes=_Processes(),
    )
    service = MaterialIngestionService(
        repo, execution_mode="scheduled", scheduler=scheduler, stable_seconds=0,
    )
    try:
        service.discover_and_submit_hashes()
        service.discover_and_submit_hashes()
        asset_id = repo.list_assets("one")[0].id
        repo.update_asset_tags("one", asset_id, ["人工标注"])
        hash_grant = scheduler.pick_and_grant()
        assert hash_grant is not None
        source_sha = service.run_granted_hash(hash_grant)
        assert source_sha is not None
        probe_grant = scheduler.pick_and_grant()
        assert probe_grant is not None and probe_grant.unit_key.startswith("probe-meta:v1:")
        candidate = repo.probe_records.material_probe_candidate_for_grant(probe_grant)
        facts = parse_ffprobe_output(probe_payload())
        scheduler.complete_unit(
            probe_grant, checkpoint_database_path=repo.database_path,
            checkpoint_write=lambda conn, active: repo.probe_records.commit_material_probe(
                conn, active, candidate, facts,
            ),
        )
        legacy_payload = json.loads(facts.checkpoint_json())
        for stream in legacy_payload["streams"]:
            stream.pop("rotation_degrees")
            stream.pop("sample_aspect_ratio")
        rate_only_json = json.dumps(legacy_payload, sort_keys=True, separators=(",", ":"))
        assert not probe_checkpoint_needs_rate_refresh(rate_only_json)
        rate_only_video = MaterialProbeFacts.from_checkpoint_json(rate_only_json).streams[0]
        assert rate_only_video.avg_frame_rate_fps == 29.97 and rate_only_video.display_size is None
        for stream in legacy_payload["streams"]:
            stream.pop("avg_frame_rate_fps")
            stream.pop("r_frame_rate_fps")
        legacy_json = json.dumps(legacy_payload, sort_keys=True, separators=(",", ":"))
        assert probe_checkpoint_needs_rate_refresh(legacy_json)
        with sqlite3.connect(repo.database_path) as conn:
            conn.execute(
                "UPDATE material_analysis_checkpoints SET result_json=?, result_ref=? "
                "WHERE unit_key=?",
                (legacy_json, "sha256:" + hashlib.sha256(legacy_json.encode()).hexdigest(),
                 probe_grant.unit_key),
            )
        assert repo.probe_records.read_material_display_geometry("one", asset_id) is None
        dependency = MaterialProbeDependency(
            "one", asset_id, source_sha, hash_grant.input_digest,
        )
        assert repo.probe_records.material_probe_key_for_dependency(dependency) == material_probe_unit_key(
            source_sha, version=2,
        )
        assert repo.scene_records.pending_material_scene_dependencies() == []
        assert len(service.submit_pending_probe_dependencies()) == 1
        v2_grant = scheduler.pick_and_grant()
        assert v2_grant is not None and v2_grant.unit_key == material_probe_unit_key(
            source_sha, version=2,
        )
        v2_candidate = repo.probe_records.material_probe_candidate_for_grant(v2_grant)
        scheduler.complete_unit(
            v2_grant, checkpoint_database_path=repo.database_path,
            checkpoint_write=lambda conn, active: repo.probe_records.commit_material_probe(
                conn, active, v2_candidate, facts,
            ),
        )
        assert repo.scene_records.pending_material_scene_dependencies() == [dependency]
        assert len(repo.scene_records.pending_material_scene_windows()) == 1
        assert repo.get_asset("one", asset_id).user_tags == ["人工标注"]
        with sqlite3.connect(repo.database_path) as conn:
            assert conn.execute(
                "SELECT COUNT(*) FROM material_analysis_checkpoints "
                "WHERE unit_key LIKE 'probe-meta:v%:%'"
            ).fetchone() == (2,)
        restarted = ProductionRepository(repo.database_path, library)
        assert restarted.probe_records.material_probe_key_for_dependency(dependency) == v2_grant.unit_key
        assert len(service.submit_pending_probe_dependencies()) == 1
        with sqlite3.connect(repo.database_path) as conn:
            assert conn.execute(
                "SELECT COUNT(*) FROM device_work_requests "
                "WHERE unit_key LIKE 'probe-meta:v%:%'"
            ).fetchone() == (2,)
        source.write_bytes(b"changed source")
        assert restarted.scene_records.pending_material_scene_windows() == []
    finally:
        scheduler.close()


def test_probe_checkpoint_preserves_manual_tags_and_restart_pending_marker(tmp_path: Path, probe_metadata_no_execution) -> None:
    library = tmp_path / "library"
    library.mkdir()
    source = library / "clip.mp4"
    source.write_bytes(b"source for checkpoint test")
    repo = ProductionRepository(tmp_path / "production.sqlite", library)
    repo.material_source_files.bind_material_ingestion("one", expected_directory=str(library))
    scheduler = DeviceScheduler(
        repo.database_path, tmp_path / "device.lock", owners=_CheckpointProbeOwner(repo),
        resources=_Resources(), processes=_Processes(),
    )
    service = MaterialIngestionService(
        repo, execution_mode="scheduled", scheduler=scheduler, stable_seconds=0,
    )
    try:
        service.discover_and_submit_hashes()
        service.discover_and_submit_hashes()
        asset_id = repo.list_assets("one")[0].id
        repo.update_asset_tags("one", asset_id, ["人工保留"])
        hash_grant = scheduler.pick_and_grant()
        assert hash_grant is not None
        source_sha = service.run_granted_hash(hash_grant)
        assert isinstance(source_sha, str)
        probe_grant = scheduler.pick_and_grant()
        assert probe_grant is not None and probe_grant.unit_key.startswith("probe-meta:v1:")
        candidate = repo.probe_records.material_probe_candidate_for_grant(probe_grant)
        facts = parse_ffprobe_output(probe_payload())
        scheduler.complete_unit(
            probe_grant, checkpoint_database_path=repo.database_path,
            checkpoint_write=lambda conn, active: repo.probe_records.commit_material_probe(
                conn, active, candidate, facts,
            ),
        )
        asset = repo.get_asset("one", asset_id)
        assert asset.duration_seconds == 3.25
        assert asset.user_tags == ["人工保留"]
        assert asset.analysis_status == "blocked" and not asset.segments
        with sqlite3.connect(repo.database_path) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute(
                "UPDATE material_ingestion_files SET state='ready', completed_digest=?",
                (source_sha,),
            )
            assert repo.probe_records.material_probe_source_verdict(
                "one", asset_id, source_sha, probe_grant.unit_key, conn,
            ) == "ready"
        scheduler.close()
        restarted = ProductionRepository(repo.database_path, library)
        assert restarted.scene_records.pending_material_scene_dependencies() == [
            MaterialProbeDependency("one", asset_id, source_sha, hash_grant.input_digest),
        ]
        geometry = restarted.probe_records.read_material_display_geometry("one", asset_id)
        assert geometry is not None and (geometry.width, geometry.height) == (640, 360)
        multiple_tracks = json.loads(facts.checkpoint_json())
        multiple_tracks["streams"].append({**multiple_tracks["streams"][0], "index": 2})
        multiple_tracks_json = json.dumps(multiple_tracks, sort_keys=True, separators=(",", ":"))
        with sqlite3.connect(repo.database_path) as conn:
            conn.execute(
                "UPDATE material_analysis_checkpoints SET result_json=?, result_ref=? WHERE unit_key=?",
                (multiple_tracks_json, "sha256:" + hashlib.sha256(multiple_tracks_json.encode()).hexdigest(),
                 probe_grant.unit_key),
            )
        assert restarted.probe_records.read_material_display_geometry("one", asset_id) is None
        with sqlite3.connect(repo.database_path) as conn:
            conn.execute(
                "UPDATE material_analysis_checkpoints SET result_json=?, result_ref='sha256:bad' WHERE unit_key=?",
                (facts.checkpoint_json(), probe_grant.unit_key),
            )
        assert restarted.probe_records.read_material_display_geometry("one", asset_id) is None
        assert restarted.scene_records.pending_material_scene_dependencies() == []
    finally:
        scheduler.close()


def test_probe_terminal_failure_is_persisted_and_not_auto_retried(tmp_path: Path, probe_metadata_no_execution) -> None:
    library = tmp_path / "library"
    library.mkdir()
    (library / "clip.mp4").write_bytes(b"not a decodable video")
    repo = ProductionRepository(tmp_path / "production.sqlite", library)
    repo.material_source_files.bind_material_ingestion("one", expected_directory=str(library))
    scheduler = DeviceScheduler(
        repo.database_path, tmp_path / "device.lock", owners=_CheckpointProbeOwner(repo),
        resources=_Resources(), processes=_Processes(),
    )
    service = MaterialIngestionService(
        repo, execution_mode="scheduled", scheduler=scheduler, stable_seconds=0,
    )
    try:
        service.discover_and_submit_hashes()
        service.discover_and_submit_hashes()
        asset_id = repo.list_assets("one")[0].id
        hash_grant = scheduler.pick_and_grant()
        assert hash_grant is not None
        assert service.run_granted_hash(hash_grant) is not None
        probe_grant = scheduler.pick_and_grant()
        assert probe_grant is not None
        candidate = repo.probe_records.material_probe_candidate_for_grant(probe_grant)
        scheduler.fail_unit(
            probe_grant, reason="probe_invalid_media",
            failure_write=lambda conn, active: repo.probe_records.fail_material_probe(
                conn, active, candidate, "probe_invalid_media",
            ),
        )
        failed_asset = repo.get_asset("one", asset_id)
        assert failed_asset.analysis_status == "failed"
        assert "当前不会自动重试" in failed_asset.analysis_message
        assert "手动重试" not in failed_asset.analysis_message
        with sqlite3.connect(repo.database_path) as conn:
            assert conn.execute(
                "SELECT state FROM material_ingestion_files"
            ).fetchone() == ("failed",)
            assert conn.execute(
                "SELECT state, last_failure_reason FROM device_work_requests WHERE id=?",
                (probe_grant.request_id,),
            ).fetchone() == ("failed", "probe_invalid_media")
            assert conn.execute(
                "SELECT COUNT(*) FROM material_analysis_checkpoints WHERE unit_key LIKE 'probe-meta:v1:%'"
            ).fetchone() == (0,)
        assert service.discover_and_submit_hashes() == []
        with sqlite3.connect(repo.database_path) as conn:
            assert conn.execute("SELECT COUNT(*) FROM device_work_requests").fetchone() == (2,)
    finally:
        scheduler.close()


@pytest.mark.parametrize("supplement,coded_size,sar,rotation,display_size", [
    (False, "96x54", "1:1", 0, (96, 54)),
    (False, "96x54", "1:1", 90, (54, 96)),
    (False, "54x96", "2:1", 0, (108, 96)),
    (True, "64x64", "1:1", 0, (64, 64)),
])
def test_real_short_video_ffprobe_uses_grant(
    tmp_path: Path, supplement, coded_size, sar, rotation, display_size,
) -> None:
    pytest.importorskip("app.granted_subprocess")
    host = pytest.importorskip("app.host_resource_probes")
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None or shutil.which("ffprobe") is None:
        pytest.skip("FFmpeg tools are not installed")
    library = tmp_path / "library"
    library.mkdir()
    source = library / "short.mp4"
    encoded = tmp_path / "unrotated.mp4" if rotation else source
    subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi",
         "-i", f"color=c=blue:s={coded_size}:r=30", "-f", "lavfi",
         "-i", "anullsrc=r=48000:cl=stereo", "-vf", f"setsar={sar.replace(':', '/')}",
         "-t", "1", "-c:v", "libx264", "-threads", "1", "-c:a", "aac",
         "-pix_fmt", "yuv420p", "-y", str(encoded)],
        check=True, capture_output=True, timeout=10,
    )
    if rotation:
        remux = subprocess.run(
            [ffmpeg, "-v", "error", "-display_rotation:v:0", str(rotation),
             "-i", str(encoded), "-c", "copy", str(source)],
            capture_output=True, timeout=10,
        )
        if b"Unrecognized option 'display_rotation" in remux.stderr:
            subprocess.run(
                [ffmpeg, "-v", "error", "-i", str(encoded), "-c", "copy",
                 "-metadata:s:v:0", f"rotate={rotation}", str(source)],
                check=True, capture_output=True, timeout=10,
            )
        else:
            remux.check_returncode()
    repo = ProductionRepository(tmp_path / "production.sqlite", library)
    repo.material_source_files.bind_material_ingestion("one", expected_directory=str(library))
    resources = host.HostResourceProbe(
        repo.database_path, disk_paths=(tmp_path,),
        # Isolate pressure policy while retaining the real grant, resource probe,
        # ffprobe process and checkpoint; this is not machine calibration.
        budget=host.HostBudget(100, 64 * 1024 * 1024, 2**63, 0, 2**63, 8 * 1024 * 1024, 0.02),
        memory_monitor=IsolatedMemoryMonitor(),
    )
    scheduler = DeviceScheduler(
        repo.database_path, tmp_path / "device.lock", owners=MaterialHashOwnerVerifier(repo, completed_only=supplement),
        resources=resources, processes=host.HostProcessProbe(),
    )
    service = MaterialIngestionService(
        repo, execution_mode="scheduled", scheduler=scheduler, stable_seconds=0,
    )
    executor = MaterialHashUnitExecutor()
    executor.bind(service)
    try:
        if supplement:
            legacy = MaterialIngestionService(repo, stable_seconds=0)
            legacy.scan_once()
            legacy.confirm_copy_complete("one", relative_path=source.name,
                expected_revision=repo.material_source_files.material_copy_revision(source.stat()),
                confirmation_source="manual", verified_owner_user_id="member")
            original = legacy.scan_once()[0]

            def read_current(conn):
                return repo.get_asset("one", original.id, connection=conn)

            # Complete the default scan of a same-path replacement after the
            # first lookup and before the postponed request enters its write transaction.
            replacement = tmp_path / "replacement.mp4"
            shutil.copyfile(source, replacement)
            with replacement.open("ab") as output:
                output.write(bytes.fromhex("0000000866726565"))  # A valid empty MP4 free box.
            replacement.replace(source)
            legacy.scan_once()
            legacy.confirm_copy_complete("one", relative_path=source.name,
                expected_revision=repo.material_source_files.material_copy_revision(source.stat()),
                confirmation_source="manual", verified_owner_user_id="member")
            refreshed = legacy.scan_once()[0]
            assert refreshed.id == original.id and refreshed.updated_at != original.updated_at
            with pytest.raises(ValueError, match="素材修订已变化"):
                executor.request_completed_source_probe(original, read_current)
            with sqlite3.connect(repo.database_path) as conn:
                assert conn.execute("SELECT count(*) FROM device_work_requests").fetchone() == (0,)
                assert conn.execute("SELECT provisional_revision FROM material_ingestion_files").fetchone() == (None,)

            original = refreshed
            hash_id = executor.request_completed_source_probe(original, read_current)
            assert executor.request_completed_source_probe(original, read_current) == hash_id
        else:
            service.discover_and_submit_hashes()
            service.discover_and_submit_hashes()
        hash_grant = scheduler.pick_and_grant()
        assert hash_grant is not None
        executor.execute(hash_grant, scheduler)
        scheduler.assert_released(hash_grant)
        probe_grant = scheduler.pick_and_grant()
        assert probe_grant is not None and probe_grant.unit_key.startswith("probe-meta:v1:")
        executor.execute(probe_grant, scheduler)
        scheduler.assert_released(probe_grant)
        asset = repo.list_assets("one")[0]
        assert asset.duration_seconds is not None and asset.duration_seconds > 0
        restarted = ProductionRepository(repo.database_path, library)
        geometry = restarted.probe_records.read_material_display_geometry("one", asset.id)
        assert geometry is not None
        assert (geometry.width, geometry.height) == display_size
        assert geometry.rotation_degrees == rotation
        assert geometry.sample_aspect_ratio == tuple(map(int, sar.split(":")))
        assert geometry.stream_index == 0
        assert geometry.source_sha256 == probe_grant.input_digest
        assert geometry.provisional_revision == hash_grant.input_digest
        assert restarted.probe_records.read_material_display_geometry("different_workspace", asset.id) is None
        if supplement:
            assert asset.analysis_status == "ready" and asset.segments == original.segments
            assert asset.updated_at == original.updated_at
            assert executor.request_completed_source_probe(asset, read_current) == probe_grant.request_id
            assert not repo.scene_records.pending_material_scene_dependencies()
            from app.media_execution.bound_cut import read_bound_cut_source
            actor = SimpleNamespace(workspace_id="one", user_id=None, member_id="member")
            assert read_bound_cut_source(repo, actor, asset.id)["frame_rate"] == 30.0
        else:
            assert asset.analysis_status == "blocked" and not asset.segments
            assert repo.scene_records.pending_material_scene_dependencies() == [
                MaterialProbeDependency("one", asset.id, probe_grant.input_digest,
                                        hash_grant.input_digest),
            ]
        with sqlite3.connect(repo.database_path) as conn:
            result = conn.execute(
                "SELECT result_json, result_ref FROM material_analysis_checkpoints "
                "WHERE unit_key LIKE 'probe-meta:v1:%'"
            ).fetchone()
            assert result is not None
            facts = MaterialProbeFacts.from_checkpoint_json(result[0])
            assert facts.streams[0].kind == "video"
            assert geometry.checkpoint_ref == result[1]
            assert conn.execute(
                "SELECT state FROM device_work_requests WHERE id=?", (probe_grant.request_id,)
            ).fetchone() == ("done",)
        with source.open("ab") as output:
            output.write(bytes.fromhex("0000000866726565"))
        assert restarted.probe_records.read_material_display_geometry("one", asset.id) is None
    finally:
        scheduler.close()


def test_real_invalid_media_ffprobe_failure_is_terminal(tmp_path: Path) -> None:
    pytest.importorskip("app.granted_subprocess")
    host = pytest.importorskip("app.host_resource_probes")
    if shutil.which("ffprobe") is None:
        pytest.skip("ffprobe is not installed")
    library = tmp_path / "library"
    library.mkdir()
    (library / "broken.mp4").write_bytes(b"not a video")
    repo = ProductionRepository(tmp_path / "production.sqlite", library)
    repo.material_source_files.bind_material_ingestion("one", expected_directory=str(library))
    resources = host.HostResourceProbe(
        repo.database_path, disk_paths=(tmp_path,),
        # Isolate pressure policy while retaining the real grant, resource probe,
        # ffprobe process and checkpoint; this is not machine calibration.
        budget=host.HostBudget(100, 64 * 1024 * 1024, 2**63, 0, 2**63, 8 * 1024 * 1024, 0.02),
        memory_monitor=IsolatedMemoryMonitor(),
    )
    scheduler = DeviceScheduler(
        repo.database_path, tmp_path / "device.lock", owners=MaterialHashOwnerVerifier(repo),
        resources=resources, processes=host.HostProcessProbe(),
    )
    service = MaterialIngestionService(
        repo, execution_mode="scheduled", scheduler=scheduler, stable_seconds=0,
    )
    executor = MaterialHashUnitExecutor()
    executor.bind(service)
    try:
        service.discover_and_submit_hashes()
        service.discover_and_submit_hashes()
        hash_grant = scheduler.pick_and_grant()
        assert hash_grant is not None
        executor.execute(hash_grant, scheduler)
        scheduler.assert_released(hash_grant)
        probe_grant = scheduler.pick_and_grant()
        assert probe_grant is not None
        executor.execute(probe_grant, scheduler)
        scheduler.assert_released(probe_grant)
        assert repo.list_assets("one")[0].analysis_status == "failed"
        with sqlite3.connect(repo.database_path) as conn:
            assert conn.execute(
                "SELECT state, last_failure_reason FROM device_work_requests WHERE id=?",
                (probe_grant.request_id,),
            ).fetchone() == ("failed", "probe_failed")
            assert conn.execute(
                "SELECT COUNT(*) FROM material_analysis_checkpoints WHERE unit_key LIKE 'probe-meta:v1:%'"
            ).fetchone() == (0,)
        assert service.discover_and_submit_hashes() == []
    finally:
        scheduler.close()


def test_probe_timeout_cleans_child_and_persists_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("app.granted_subprocess")
    host = pytest.importorskip("app.host_resource_probes")
    fake_probe = tmp_path / "ffprobe"
    fake_probe.write_text("#!/bin/sh\nsleep 5\n")
    fake_probe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setattr("app.material_ingestion.PROBE_TIMEOUT_SECONDS", 0.2)
    library = tmp_path / "library"
    library.mkdir()
    (library / "clip.mp4").write_bytes(b"source for timeout")
    repo = ProductionRepository(tmp_path / "production.sqlite", library)
    repo.material_source_files.bind_material_ingestion("one", expected_directory=str(library))
    resources = host.HostResourceProbe(
        repo.database_path, disk_paths=(tmp_path,),
        # Isolate pressure policy while retaining the real grant, resource probe,
        # ffprobe process and checkpoint; this is not machine calibration.
        budget=host.HostBudget(100, 64 * 1024 * 1024, 2**63, 0, 2**63, 8 * 1024 * 1024, 0.02),
        memory_monitor=IsolatedMemoryMonitor(),
    )
    scheduler = DeviceScheduler(
        repo.database_path, tmp_path / "device.lock", owners=MaterialHashOwnerVerifier(repo),
        resources=resources, processes=host.HostProcessProbe(),
    )
    service = MaterialIngestionService(
        repo, execution_mode="scheduled", scheduler=scheduler, stable_seconds=0,
    )
    executor = MaterialHashUnitExecutor()
    executor.bind(service)
    try:
        service.discover_and_submit_hashes()
        service.discover_and_submit_hashes()
        hash_grant = scheduler.pick_and_grant()
        assert hash_grant is not None
        executor.execute(hash_grant, scheduler)
        scheduler.assert_released(hash_grant)
        probe_grant = scheduler.pick_and_grant()
        assert probe_grant is not None
        executor.execute(probe_grant, scheduler)
        scheduler.assert_released(probe_grant)
        with sqlite3.connect(repo.database_path) as conn:
            assert conn.execute(
                "SELECT state, last_failure_reason FROM device_work_requests WHERE id=?",
                (probe_grant.request_id,),
            ).fetchone() == ("failed", "probe_timeout")
        assert repo.list_assets("one")[0].analysis_status == "failed"
    finally:
        scheduler.close()


def test_probe_stop_cancels_registered_child_and_defers_without_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("app.granted_subprocess")
    host = pytest.importorskip("app.host_resource_probes")
    marker = tmp_path / "started"
    fake_probe = tmp_path / "ffprobe"
    fake_probe.write_text(
        "#!/bin/sh\nprintf started > " + shlex.quote(str(marker)) + "\nsleep 5\n"
    )
    fake_probe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    library = tmp_path / "library"
    library.mkdir()
    (library / "clip.mp4").write_bytes(b"source for cancellation")
    repo = ProductionRepository(tmp_path / "production.sqlite", library)
    repo.material_source_files.bind_material_ingestion("one", expected_directory=str(library))
    resources = host.HostResourceProbe(
        repo.database_path, disk_paths=(tmp_path,),
        # Isolate pressure policy while retaining the real grant, resource probe,
        # ffprobe process and checkpoint; this is not machine calibration.
        budget=host.HostBudget(100, 64 * 1024 * 1024, 2**63, 0, 2**63, 8 * 1024 * 1024, 0.02),
        memory_monitor=IsolatedMemoryMonitor(),
    )
    scheduler = DeviceScheduler(
        repo.database_path, tmp_path / "device.lock", owners=MaterialHashOwnerVerifier(repo),
        resources=resources, processes=host.HostProcessProbe(),
    )
    service = MaterialIngestionService(
        repo, execution_mode="scheduled", scheduler=scheduler, stable_seconds=0,
    )
    executor = MaterialHashUnitExecutor()
    executor.bind(service)
    try:
        service.discover_and_submit_hashes()
        service.discover_and_submit_hashes()
        hash_grant = scheduler.pick_and_grant()
        assert hash_grant is not None
        executor.execute(hash_grant, scheduler)
        scheduler.assert_released(hash_grant)
        probe_grant = scheduler.pick_and_grant()
        assert probe_grant is not None
        errors: list[BaseException] = []

        def execute_probe() -> None:
            try:
                executor.execute(probe_grant, scheduler)
            except BaseException as exc:
                errors.append(exc)

        worker = threading.Thread(target=execute_probe)
        worker.start()
        deadline = time.monotonic() + 3
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert marker.exists(), "the test command must start under its registered grant"
        service.stop()
        worker.join(timeout=3)
        assert not worker.is_alive() and not errors
        scheduler.assert_released(probe_grant)
        with sqlite3.connect(repo.database_path) as conn:
            assert conn.execute(
                "SELECT state, wait_reason FROM device_work_requests WHERE id=?",
                (probe_grant.request_id,),
            ).fetchone() == ("blocked", "worker_interrupted")
            assert conn.execute(
                "SELECT COUNT(*) FROM material_analysis_checkpoints WHERE unit_key LIKE 'probe-meta:v1:%'"
            ).fetchone() == (0,)
    finally:
        scheduler.close()


@pytest.mark.parametrize(
    ("change", "wait_reason"),
    [("removed", "dependency_unavailable"), ("rewritten", "input_stale")],
)
def test_probe_source_change_before_exec_defers_without_checkpoint(
    tmp_path: Path, change: str, wait_reason: str,
) -> None:
    pytest.importorskip("app.granted_subprocess")
    library = tmp_path / "library"
    library.mkdir()
    source = library / "clip.mp4"
    source.write_bytes(b"first version")
    repo = ProductionRepository(tmp_path / "production.sqlite", library)
    repo.material_source_files.bind_material_ingestion("one", expected_directory=str(library))
    scheduler = DeviceScheduler(
        repo.database_path, tmp_path / "device.lock", owners=MaterialHashOwnerVerifier(repo),
        resources=_Resources(), processes=_Processes(),
    )
    service = MaterialIngestionService(
        repo, execution_mode="scheduled", scheduler=scheduler, stable_seconds=0,
    )
    try:
        service.discover_and_submit_hashes()
        service.discover_and_submit_hashes()
        hash_grant = scheduler.pick_and_grant()
        assert hash_grant is not None
        assert service.run_granted_hash(hash_grant) is not None
        probe_grant = scheduler.pick_and_grant()
        assert probe_grant is not None
        if change == "removed":
            library.rename(tmp_path / "disconnected")
        else:
            source.write_bytes(b"second version is different")
        assert service.run_granted_probe(probe_grant) is None
        scheduler.assert_released(probe_grant)
        with sqlite3.connect(repo.database_path) as conn:
            assert conn.execute(
                "SELECT state, wait_reason FROM device_work_requests WHERE id=?",
                (probe_grant.request_id,),
            ).fetchone() == ("blocked", wait_reason)
            assert conn.execute(
                "SELECT COUNT(*) FROM material_analysis_checkpoints WHERE unit_key LIKE 'probe-meta:v1:%'"
            ).fetchone() == (0,)
    finally:
        scheduler.close()


@pytest.mark.parametrize("blocked", [False, True])
@pytest.mark.parametrize("new_exists", [False, True])
def test_legacy_probe_request_replaced_once_without_losing_wait_age(
    tmp_path: Path, blocked: bool, new_exists: bool,
) -> None:
    if not hasattr(DeviceScheduler, "replace_unexecuted_request"):
        pytest.skip("SCHED replacement contract not yet integrated")
    pytest.importorskip("app.granted_subprocess")
    library = tmp_path / "library"
    library.mkdir()
    (library / "clip.mp4").write_bytes(b"source for legacy queue")
    repo = ProductionRepository(tmp_path / "production.sqlite", library)
    repo.material_source_files.bind_material_ingestion("one", expected_directory=str(library))
    scheduler = DeviceScheduler(
        repo.database_path, tmp_path / "device.lock", owners=MaterialHashOwnerVerifier(repo),
        resources=_Resources(), processes=_Processes(),
    )
    service = MaterialIngestionService(
        repo, execution_mode="scheduled", scheduler=scheduler, stable_seconds=0,
    )
    try:
        service.discover_and_submit_hashes()
        service.discover_and_submit_hashes()
        hash_grant = scheduler.pick_and_grant()
        assert hash_grant is not None
        result = repo.hash_intake.hash_granted_material(hash_grant, scheduler.assert_grant)
        scheduler.complete_unit(
            hash_grant, checkpoint_database_path=repo.database_path,
            checkpoint_write=lambda conn, active: repo.hash_records.commit_material_hash(conn, active, result, source_verdict=repo.hash_intake.material_hash_verdict),
        )
        asset_id = repo.list_assets("one")[0].id
        old_stage = hashlib.sha256(json.dumps({
            "stage": "probe-scene:v1", "source_sha256": result.source_sha256,
            "probe_contract": "bounded-window:v1",
        }, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        old_key = f"probe-scene:v1:{old_stage}"

        class LegacyOwner(MaterialHashOwnerVerifier):
            def verify_submission(self, intent, actor):
                if intent.unit_key == old_key:
                    return VerifiedWork(
                        workspace_id="one", owner_type="material_asset", owner_id=asset_id,
                        input_digest=result.source_sha256, unit_key=old_key,
                        member_id=None, work_class="background",
                        resources={"kind": "material_probe_scene", "size_bytes": 23},
                        stage_input_digest=old_stage,
                    )
                return super().verify_submission(intent, actor)

            def check_current(self, request, conn):
                return "dependency" if request.unit_key == old_key else super().check_current(request, conn)

        scheduler.owners = LegacyOwner(repo)
        old = scheduler.submit(
            SubmissionIntent("one", "material_asset", asset_id, result.source_sha256,
                             old_key, SchedulePolicy()),
            MaterialHashServiceActor("one", str(library.resolve())),
        )
        if blocked:
            assert scheduler.pick_and_grant() is None
        scheduler.owners = MaterialHashOwnerVerifier(repo)
        prior_new_id = None
        if new_exists:
            prior_new_id = scheduler.submit(
                SubmissionIntent(
                    "one", "material_asset", asset_id, result.source_sha256,
                    material_probe_unit_key(result.source_sha256), SchedulePolicy(),
                ),
                MaterialHashServiceActor("one", str(library.resolve())),
            ).id
        with sqlite3.connect(repo.database_path) as conn:
            before = conn.execute(
                "SELECT first_ready_at_utc, eligible_wait_seconds FROM device_work_requests WHERE id=?",
                (old.id,),
            ).fetchone()
        replacement = service.submit_pending_probe_dependencies()
        assert len(replacement) == 1
        if prior_new_id is not None:
            assert replacement == [prior_new_id]
        assert service.submit_pending_probe_dependencies() == replacement
        with sqlite3.connect(repo.database_path) as conn:
            old_state = conn.execute(
                "SELECT state, wait_reason FROM device_work_requests WHERE id=?", (old.id,)
            ).fetchone()
            new = conn.execute(
                "SELECT first_ready_at_utc, eligible_wait_seconds FROM device_work_requests WHERE id=?",
                (replacement[0],),
            ).fetchone()
            assert old_state == ("cancelled", f"replaced_by:{replacement[0]}")
            assert new == before
            assert conn.execute("SELECT COUNT(*) FROM device_work_requests").fetchone() == (3,)
            conn.execute(
                "UPDATE device_work_requests SET state='done' WHERE id=?", (old.id,)
            )
        with pytest.raises(ValueError, match="拒绝自动替换"):
            service.submit_pending_probe_dependencies()
    finally:
        scheduler.close()


def test_probe_checkpoint_sql_refusal_rolls_back_asset_and_keeps_original_permit(tmp_path, monkeypatch, probe_metadata_no_execution):
    from app.materials.probe_records import MaterialProbeRecordStore

    library = tmp_path / "library"
    library.mkdir()
    (library / "clip.mp4").write_bytes(b"isolated checkpoint source")
    repo = ProductionRepository(tmp_path / "production.sqlite", library)
    assert isinstance(repo.probe_records, MaterialProbeRecordStore)
    repo.material_source_files.bind_material_ingestion("one", expected_directory=str(library))
    scheduler = DeviceScheduler(repo.database_path, tmp_path / "device.lock",
        owners=_CheckpointProbeOwner(repo), resources=_Resources(), processes=_Processes())
    service = MaterialIngestionService(repo, execution_mode="scheduled", scheduler=scheduler, stable_seconds=0)
    try:
        service.discover_and_submit_hashes()
        service.discover_and_submit_hashes()
        hash_grant = scheduler.pick_and_grant()
        assert hash_grant is not None
        assert service.run_granted_hash(hash_grant) is not None
        probe_grant = scheduler.pick_and_grant()
        assert probe_grant is not None
        candidate = repo.probe_records.material_probe_candidate_for_grant(probe_grant)
        original_asset = repo.get_asset("one", candidate.asset_id)
        with sqlite3.connect(repo.database_path) as connection:
            original_request = connection.execute("SELECT * FROM device_work_requests WHERE id=?", (probe_grant.request_id,)).fetchone()
            original_permit = connection.execute("SELECT * FROM device_permit WHERE id=1").fetchone()
            connection.execute("""CREATE TRIGGER refuse_probe_checkpoint BEFORE INSERT ON material_analysis_checkpoints
                WHEN NEW.unit_key LIKE 'probe-meta:%'
                BEGIN SELECT RAISE(ABORT, 'isolated probe checkpoint refusal'); END""")
        applied = []
        apply_metadata = repo.probe_records._apply_probe_metadata

        def observe_metadata(connection, *args):
            assert connection.in_transaction
            result = apply_metadata(connection, *args)
            assert json.loads(connection.execute("SELECT payload FROM material_assets WHERE id=?", (candidate.asset_id,)).fetchone()[0])["duration_seconds"] == 3.25
            applied.append(connection)
            return result

        monkeypatch.setattr(repo.probe_records, "_apply_probe_metadata", observe_metadata)
        with pytest.raises(sqlite3.IntegrityError, match="isolated probe checkpoint refusal"):
            scheduler.complete_unit(probe_grant, checkpoint_database_path=repo.database_path,
                checkpoint_write=lambda conn, active: repo.probe_records.commit_material_probe(
                    conn, active, candidate, parse_ffprobe_output(probe_payload()),
                ))
        assert len(applied) == 1
        assert repo.get_asset("one", candidate.asset_id) == original_asset
        with sqlite3.connect(repo.database_path) as connection:
            assert connection.execute("SELECT * FROM device_work_requests WHERE id=?", (probe_grant.request_id,)).fetchone() == original_request
            assert connection.execute("SELECT * FROM device_permit WHERE id=1").fetchone() == original_permit
            assert connection.execute("SELECT COUNT(*) FROM material_analysis_checkpoints WHERE unit_key LIKE 'probe-meta:%'").fetchone() == (0,)
            assert connection.execute("SELECT COUNT(*) FROM device_work_requests").fetchone() == (2,)
    finally:
        scheduler.close()
