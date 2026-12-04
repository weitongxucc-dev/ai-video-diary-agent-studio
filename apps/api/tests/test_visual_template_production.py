"""Isolated production proof for a pinned HTML visual template."""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from uuid import uuid4

import psutil
import pytest

import app.main as main
from app.creation.video_template_use_case import VideoTemplateUseCase
from app.creation.visual_template_reuse import instantiate_components
from app.creation.contracts import TimelineVersion
from app.creation_execution import CreationExecutionActor, revision_digest, submit_creation_stage
from app.montage import (
    creation_task_montage_plan_from_payload,
    creation_task_montage_plan_to_payload,
)
from test_montage_pipeline import (  # noqa: F401
    person_render_edit_state, permitted_media_state,
)
from test_visual_preview_application import visual_application  # noqa: F401,F811


@pytest.mark.skipif(
    not all(shutil.which(name) for name in ("ffmpeg", "ffprobe"))
    or not os.environ.get("YAOHE_TEMPLATE_ELECTRON")
    or not os.environ.get("YAOHE_TEMPLATE_RENDERER"),
    reason="native media tools or isolated template renderer unavailable",
)
def test_pinned_lower_corporate_produces_mp4_and_reuses_without_old_values(
    visual_application, tmp_path, monkeypatch,  # noqa: F811
):
    state = visual_application
    state.media.exact_preview = main._exact_preview_use_case(state.production)
    original_task = state.production.task_records.get_creation_task(
        "local", state.task.id,
    )
    original_base = state.production.timeline_records.get_timeline_version(
        "local", original_task.current_timeline_version_id,
    )
    current_montage = creation_task_montage_plan_from_payload(
        state.production.get_creation_task_montage_plan("local", state.task.id),
    )
    short_clip = replace(
        current_montage.clips[0],
        source_end_seconds=min(current_montage.clips[0].source_end_seconds, 2),
        timeline_end_seconds=2,
    )
    current_montage = replace(
        current_montage, clips=[short_clip], duration_seconds=2, status="ready",
    )
    state.production.montage_plan_adoption.save_creation_task_montage_plan(
        "local", state.task.id, current_montage.id,
        creation_task_montage_plan_to_payload(current_montage),
    )
    short_base = TimelineVersion(
        id="visual-template-production-base",
        workspace_id="local",
        task_id=state.task.id,
        parent_version_id=original_base.id,
        sequence=original_base.sequence + 1,
        snapshot={
            **original_base.snapshot,
            "montage": creation_task_montage_plan_to_payload(current_montage),
            "subtitle_track_ids": [],
        },
        created_by_operation_id=None,
    )
    state.production.timeline_records.create_timeline_version(
        short_base,
        expected_current_version_id=original_base.id,
    )
    render_budget = replace(
        state.runtime.scheduler.resources.budget.cpu_render,
        max_template_count=1,
        max_output_bytes=256 * 1024**2,
        additional_disk_bytes=512 * 1024**2,
        additional_memory_bytes=768 * 1024**2,
        max_timeout_seconds=30,
        # Match extend_render_budget's measured HTML renderer preparation cap.
        max_process_threads=max(
            state.runtime.scheduler.resources.budget.cpu_render.max_process_threads,
            (psutil.cpu_count() or 1) * 16,
        ),
    )
    state.runtime.scheduler.resources.budget = replace(
        state.runtime.scheduler.resources.budget, cpu_render=render_budget,
    )
    host_budget = main._device_host_budget()
    state.runtime.registrations["creation_job"].owner.cpu_render_limits = replace(
        state.runtime.registrations["creation_job"].owner.cpu_render_limits,
        max_output_bytes=256 * 1024**2,
        timeout_seconds=30,
    )
    monkeypatch.setattr(
        main, "_device_host_budget",
        lambda: replace(host_budget, cpu_render=render_budget),
    )

    task = state.production.task_records.get_creation_task("local", state.task.id)
    base = state.production.timeline_records.get_timeline_version(
        "local", task.current_timeline_version_id,
    )
    template_response = state.client.get(
        "/api/video-templates/builtin_visual_lower-corporate",
        params={"version": 1},
    )
    assert template_response.status_code == 200, template_response.text
    visual = template_response.json()["settings"]["visual"]
    text_bindings = [item for item in visual["bindings"] if item["kind"] == "text"]
    values = {item["key"]: item["default"] for item in visual["bindings"]}
    values[text_bindings[0]["key"]] = "Morgan Reed"
    values[text_bindings[1]["key"]] = "Turbine Operations Lead"
    definition = {**visual, "values": values}
    layer = {
        "kind": "template",
        "id": "lower-corporate-production-proof",
        "name": "人物名片·商务 · v1",
        "template_id": "builtin_visual_lower-corporate",
        "template_version": 1,
        "definition": definition,
        "start_seconds": 0,
        "end_seconds": 2,
        "x": .5,
        "y": .78,
        "width": .8,
        "opacity": 1,
        "keyframes": [],
        "z_index": 1000,
        "animation_offset_seconds": 0,
    }
    payload = {
        "request_id": str(uuid4()),
        "expected_timeline_version_id": base.id,
        "expected_timeline_sequence": base.sequence,
        "operation_type": "EditGraphicOverlay",
        "overlay_action": "add",
        "graphic_overlay": layer,
    }
    draft = state.client.post(
        f"{state.base_url}/edits/exact/preview?draft=true", json=payload,
    )
    assert draft.status_code == 200, draft.text
    proposal = draft.json()["proposal"]
    confirmed = state.client.post(
        f"{state.base_url}/edits/{proposal['id']}/confirm",
        json={"request_id": str(uuid4())},
    )
    assert confirmed.status_code == 200, confirmed.text
    adopted_task = state.production.task_records.get_creation_task("local", task.id)
    adopted = state.production.timeline_records.get_timeline_version(
        "local", adopted_task.current_timeline_version_id,
    )
    adopted_montage = creation_task_montage_plan_from_payload(
        adopted.snapshot["montage"],
    )
    saved = next(
        item for item in adopted_montage.graphic_overlays
        if item["id"] == layer["id"]
    )
    assert saved["template_id"] == "builtin_visual_lower-corporate"
    assert saved["template_version"] == 1
    assert saved["definition"]["values"] == values
    assert saved["definition"]["provenance"] == visual["provenance"]

    registration = state.runtime.registrations["creation_job"]
    audio_budget = main._device_operation_budget("cpu_audio")
    from app.graphic_sources import graphic_source_facts
    registration.owner.graphic_source_facts = (
        lambda workspace, task_id, reference, *, actor, connection=None:
        graphic_source_facts(
            state.production, main.artifact_store, workspace, task_id,
            reference, actor=actor, connection=connection,
        )
    )
    registration.owner.audio_mix_facts = (
        lambda workspace, task_id, montage, *, actor, connection=None:
        main._task_audio().mix_facts(
            workspace, task_id, montage.audio_timeline,
            montage.duration_seconds, actor=actor,
            normalize_voice_sources=montage.narration_linkage_created_audio_timeline,
            budget=audio_budget, connection=connection,
        )
    )
    registration.executor.render_action = (
        lambda workspace, task_id, context:
        main._render_creation_task_montage_for_workspace(
            workspace, task_id, render_context=context,
        )
    )
    registration.executor.render_is_valid = (
        lambda workspace, task_id, context:
        main._creation_render_is_valid(
            workspace, task_id, render_context=context,
        )
    )
    actor = CreationExecutionActor("local", task.owner_user_id)
    script = state.production.script_records.get_creation_task_script(
        "local", task.confirmed_script_id,
    )
    plan = state.production.plan_records.get_creation_plan("local", task.plan_id)
    plan.duration_target_seconds = 2
    with state.production._connect() as connection:
        state.production.plan_records.write_plan_payload(
            connection, "local", plan,
        )
    job = main.creation_execution.start(
        "local", task.id, script.id, revision_digest(script, plan), actor=actor,
    )
    request_id = submit_creation_stage(
        main.creation_execution, state.runtime.scheduler, job, actor,
    )
    assert request_id is not None
    with state.production._connect() as connection:
        render_resources = json.loads(connection.execute(
            "SELECT resources_json FROM device_work_requests WHERE id=?",
            (request_id,),
        ).fetchone()[0])
    from app.media.template_frames import renderer_identity
    assert render_resources["template_count"] == 1
    assert render_resources["template_renderer"] == renderer_identity()
    grant = state.runtime.scheduler.pick_and_grant()
    assert grant is not None and grant.request_id == request_id
    registration.executor.execute(grant, state.runtime.scheduler)
    state.runtime.scheduler.assert_released(grant)
    finished = state.production.job_records.get_job_run("local", job.id)
    assert finished.status == "succeeded", finished.failure_reason

    output_response = state.client.get(f"{state.base_url}/output")
    assert output_response.status_code == 200
    output = tmp_path / "lower-corporate-output.mp4"
    output.write_bytes(output_response.content)
    probe = json.loads(subprocess.run(
        [
            "ffprobe", "-v", "error", "-count_frames",
            "-show_entries",
            "stream=codec_type,codec_name,width,height,nb_read_frames:format=duration",
            "-of", "json", str(output),
        ],
        check=True, capture_output=True, text=True,
    ).stdout)
    video = next(item for item in probe["streams"] if item["codec_type"] == "video")
    assert (video["codec_name"], video["width"], video["height"]) == (
        "h264", 1080, 1920,
    )
    assert int(video["nb_read_frames"]) == 60
    assert float(probe["format"]["duration"]) == pytest.approx(2, abs=.1)
    assert any(item["codec_type"] == "audio" for item in probe["streams"])

    frame = tmp_path / "lower-corporate-frame.png"
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y", "-ss", "1.0", "-i", str(output),
            "-frames:v", "1", "-vf", "scale=540:960", str(frame),
        ],
        check=True, capture_output=True,
    )
    assert frame.stat().st_size > 1000

    template_case = VideoTemplateUseCase(state.production)
    rendered_montage = creation_task_montage_plan_from_payload(
        state.production.get_creation_task_montage_plan("local", task.id),
    )
    rendered_montage.status = "rendered"
    rendered_montage.output_path = f"artifacts/{task.id}/{job.id}/preview.mp4"
    source_template = template_case.build_from_task(
        "local", task.id,
        state.production.task_records.get_creation_task("local", task.id),
        plan, rendered_montage, [],
        name="人物名片·商务复用证明",
        style_instruction="保留姓名条布局",
        template_id="template_lower_corporate_proof",
        expected_version=None,
    )
    state.production.video_templates.save_video_template(
        source_template, verified_owner_user_id=task.owner_user_id,
    )
    stored = state.production.video_templates.get_video_template(
        "local", source_template.id, 1,
    )
    reused = instantiate_components(stored.settings, 2)
    assert reused[0]["template_id"] == "builtin_visual_lower-corporate"
    assert reused[0]["template_version"] == 1
    assert reused[0]["definition"]["values"] == {}

    from test_timeline_restore_application import restore_http_state
    with monkeypatch.context() as isolated:
        undo_root = tmp_path / "undo"
        undo_root.mkdir()
        undo_state = restore_http_state(undo_root, isolated)
        undo_task = undo_state.repo.task_records.get_creation_task(
            "ws", undo_state.task.id,
        )
        undo_base = undo_state.repo.timeline_records.get_timeline_version(
            "ws", undo_task.current_timeline_version_id,
        )
        undo_layer = {
            **layer,
            "id": "lower-corporate-undo-proof",
            "start_seconds": 0,
            "end_seconds": 4,
        }
        undo_payload = {
            "request_id": str(uuid4()),
            "expected_timeline_version_id": undo_base.id,
            "expected_timeline_sequence": undo_base.sequence,
            "operation_type": "EditGraphicOverlay",
            "overlay_action": "add",
            "graphic_overlay": undo_layer,
        }
        undo_draft = undo_state.client.post(
            f"{undo_state.base_url}/edits/exact/preview?draft=true",
            json=undo_payload,
        )
        assert undo_draft.status_code == 200, undo_draft.text
        undo_confirm = undo_state.client.post(
            f"{undo_state.base_url}/edits/{undo_draft.json()['proposal']['id']}/confirm",
            json={"request_id": str(uuid4())},
        )
        assert undo_confirm.status_code == 200, undo_confirm.text
        undo_operation = undo_confirm.json()["operation"]
        undo_current = undo_state.repo.task_records.get_creation_task(
            "ws", undo_state.task.id,
        )
        undo_current_version = undo_state.repo.timeline_records.get_timeline_version(
            "ws", undo_current.current_timeline_version_id,
        )
        undone = undo_state.client.post(
            f"{undo_state.base_url}/timeline/undo",
            json={
                "request_id": str(uuid4()),
                "target_operation_id": undo_operation["id"],
                "expected_timeline_version_id": undo_current.current_timeline_version_id,
                "expected_timeline_sequence": undo_current_version.sequence,
            },
        )
        assert undone.status_code == 200, undone.text
        undo_restored = undo_state.repo.get_creation_task_montage_plan(
            "ws", undo_state.task.id,
        )
        assert not any(
            item["id"] == undo_layer["id"]
            for item in undo_restored["graphic_overlays"]
        )

    evidence = {
        "task_id": task.id,
        "template_id": "builtin_visual_lower-corporate",
        "template_version": 1,
        "render_job_id": job.id,
        "adopted_timeline_version_id": adopted.id,
        "undo_operation_id": undone.json()["operation"]["id"],
        "output_path": str(output),
        "output_sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
        "output_probe": probe,
        "frame_path": str(frame),
        "reused_template_id": source_template.id,
        "reused_components": reused,
    }
    destination = os.environ.get("VISUAL_TEMPLATE_PRODUCTION_EVIDENCE_DIR")
    if destination:
        evidence_root = Path(destination)
        evidence_root.mkdir(parents=True, exist_ok=True)
        persistent_output = evidence_root / "lower-corporate-output.mp4"
        persistent_frame = evidence_root / "lower-corporate-frame.png"
        shutil.copy2(output, persistent_output)
        shutil.copy2(frame, persistent_frame)
        evidence["output_path"] = str(persistent_output)
        evidence["frame_path"] = str(persistent_frame)
        (evidence_root / "evidence.json").write_text(
            json.dumps(evidence, ensure_ascii=False, indent=2) + "\n",
        )
