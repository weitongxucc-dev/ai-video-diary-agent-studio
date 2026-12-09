from dataclasses import asdict
import json
from types import SimpleNamespace
from uuid import uuid4

from PIL import Image, ImageChops
import pytest

from app.creation.contracts import SubtitleCue
from app.creation.typography_observation import attach_final_typography, attach_preview_typography
from app.font_coverage import inspect_font_coverage, installed_font_families
from app.graphic_overlays import write_text_overlay


def test_composed_text_objects_use_the_actual_render_style_and_sample_window():
    families = installed_font_families()
    latin = next(name for name in ("Helvetica", "Liberation Sans", "DejaVu Sans") if name in families)
    cjk = next(name for name in ("PingFang SC", "Noto Sans CJK SC") if name in families)
    assert inspect_font_coverage(latin, "Hello")["status"] == "covered"
    assert inspect_font_coverage(cjk, "中文")["status"] == "covered"

    cn = SimpleNamespace(id="zh", language="zh-CN", source_language=None, status="valid",
        style={"font_family": latin}, cues=[SubtitleCue("cue-zh", None, "QA 中文", .5, 1.5)])
    en = SimpleNamespace(id="en", language="en-US", source_language="zh-CN", status="valid",
        style={"font_family": cjk}, cues=[SubtitleCue("cue-en", "cue-zh", "QA English", .5, 1.5)])
    hidden = SimpleNamespace(id="hidden", language="en-US", source_language=None, status="valid",
        style={"font_family": cjk, "enabled": False}, cues=[SubtitleCue("cue-hidden", None, "不显示", 0, 1)])
    tracks = [cn, en, hidden]
    repo = SimpleNamespace(subtitle_records=SimpleNamespace(list_subtitle_tracks=lambda *_a, **_k: tracks))
    output = "workspace://fixture.mp4"
    overlay = {"id": "title", "kind": "text", "text": "QA 中文", "start_seconds": .5, "end_seconds": 1.5,
               "font_family": latin}
    montage = {"output_path": output, "duration_seconds": 2, "graphic_overlays": [overlay]}
    frozen = [{"language": track.language, "source_language": track.source_language,
               "style": track.style, "cues": [asdict(cue) for cue in track.cues]} for track in tracks]
    version = SimpleNamespace(id="v1", workspace_id="ws", task_id="task", snapshot={
        "montage": montage, "output_refs": [output],
        "render_input_subtitle_tracks": frozen, "render_input_subtitles_visible": True,
    })
    samples = [{"timestamp_seconds": requested, "frame_timestamp_seconds": decoded,
                "object_refs": ["clip:one"], "sha256": "actual-frame"}
               for requested, decoded in ((.4, .4), (.49, .5), (1.49, 1.5), (1, None))]
    result = attach_final_typography(repo, version, output, montage, samples)
    assert result["subtitle_binding"] == "bound"
    assert samples[0]["text_objects"] == samples[2]["text_objects"] == []
    objects = {item["object_ref"]: item for item in samples[1]["text_objects"]}
    assert set(objects) == {"overlay:title", "cue:cue-zh", "cue:cue-en"}
    assert objects["cue:cue-en"]["coverage"]["family"] == latin
    assert objects["cue:cue-en"]["track_ref"] == "subtitle-track:en"
    for name in ("overlay:title", "cue:cue-zh"):
        assert objects[name]["coverage"]["status"] == "missing_glyphs"
        assert [item["codepoint"] for item in objects[name]["coverage"]["missing"]] == ["U+4E2D", "U+6587"]
    assert objects["overlay:title"]["time_range_seconds"] == [.5, 1.5]
    assert samples[3]["text_binding"] == "frame_timestamp_unavailable"
    assert samples[1]["sha256"] == "actual-frame"
    assert attach_final_typography(repo, version, "another.mp4", montage, samples)["timeline_text_status"] == "unavailable"
    preview_samples = [{"timestamp_seconds": 1, "frame_timestamp_seconds": 1, "object_refs": []}]
    attach_preview_typography({"plan": {**montage, "graphic_overlays": [{**overlay, "font_family": cjk}]},
                               "subtitle_tracks": []}, preview_samples)
    item, = preview_samples[0]["text_objects"]
    assert item["object_ref"] == "overlay:title" and item["coverage"]["status"] == "covered"


def test_replacing_an_incomplete_font_uses_the_existing_title_proposal_and_rasterizer(tmp_path, monkeypatch):
    from test_timeline_restore_application import restore_http_state

    state = restore_http_state(tmp_path, monkeypatch)
    ws, task_id = state.task.workspace_id, state.task.id
    path = state.base_url
    families = installed_font_families()
    latin = next(name for name in ("Helvetica", "Liberation Sans", "DejaVu Sans") if name in families)
    cjk = next(name for name in ("PingFang SC", "Noto Sans CJK SC") if name in families)

    def current():
        task = state.repo.task_records.get_creation_task(ws, task_id)
        return state.repo.timeline_records.get_timeline_version(ws, task.current_timeline_version_id)

    def bindings(version):
        return {"expected_timeline_version_id": version.id, "expected_timeline_sequence": version.sequence}

    def coverage(title):
        reply = state.client.get(path + "/observations", params={
            "font_query": "coverage", "family": title["font_family"], "text": title["text"]})
        assert reply.status_code == 200, reply.text
        return reply.json()["font_coverage"]

    title = {"id": "font-qa", "kind": "text", "text": "QA 中文 Font", "font_family": latin,
             "start_seconds": .25, "end_seconds": 1.25}
    create = state.client.post(path + "/edits/exact", json={**bindings(current()),
        "operation_type": "EditGraphicOverlay", "overlay_action": "add",
        "graphic_overlay": title, "request_id": str(uuid4())})
    assert create.status_code == 200, create.text
    before = current()
    old_title, = before.snapshot["montage"]["graphic_overlays"]
    before_coverage = coverage(old_title)
    assert [item["character"] for item in before_coverage["missing"]] == ["中", "文"]

    change = state.client.post(path + "/edits/exact/preview?draft=true", json={**bindings(before),
        "operation_type": "EditGraphicOverlay", "overlay_action": "update",
        "overlay_id": title["id"], "graphic_overlay": {**old_title, "font_family": cjk},
        "request_id": str(uuid4())})
    assert change.status_code == 200, change.text
    proposal = change.json()["proposal"]
    assert proposal["target_refs"] == ["overlay:font-qa"]
    assert current().id == before.id
    adopt = state.client.post(path + f"/edits/{proposal['id']}/confirm", json={"request_id": str(uuid4())})
    assert adopt.status_code == 200, adopt.text
    after = current()
    new_title, = after.snapshot["montage"]["graphic_overlays"]
    assert after.parent_version_id == before.id
    assert new_title == {**old_title, "font_family": cjk}
    assert coverage(new_title)["status"] == "covered"

    old_png, new_png = tmp_path / "font-missing.png", tmp_path / "font-covered.png"
    write_text_overlay(old_title, old_png, (1280, 720))
    write_text_overlay(new_title, new_png, (1280, 720))
    with Image.open(old_png) as old_image, Image.open(new_png) as new_image:
        assert ImageChops.difference(old_image.getchannel("A"), new_image.getchannel("A")).getbbox() is not None
    readback = state.client.get(path + f"/edits/{proposal['id']}/result")
    assert readback.status_code == 200
    assert readback.json()["result"]["operation"]["id"] == adopt.json()["operation"]["id"]
    (tmp_path / "font-edit-proof.json").write_text(json.dumps({
        "task_id": task_id, "before": bindings(before), "after": bindings(after), "object_ref": "overlay:font-qa",
        "text": title["text"], "time_range_seconds": [title["start_seconds"], title["end_seconds"]],
        "proposal_id": proposal["id"], "operation_id": adopt.json()["operation"]["id"],
        "before_coverage": before_coverage, "after_coverage": coverage(new_title),
    }, ensure_ascii=False, indent=2))


@pytest.mark.parametrize("query_fails", [False, True])
def test_font_query_does_not_supersede_the_same_turn_output_observation(query_fails):
    from app.assistant.projection import _safe_tool_result_summary
    from app.assistant.result_projection import project_business_result

    def event(name, details):
        return {"type": "tool_execution_end", "toolName": name, "isError": False, "result": {"details": details}}

    observed = {"observation_id": "sample-job", "task_id": "task", "timeline_version_id": "version",
                "samples": [{"sha256": "frame"}]}
    job = {"job_id": "sample-job", "status": "succeeded", "result_kind": "observation", "result": observed}
    answer = "文字图层在取样点有效，选用的字面缺少中字。"
    lookup = event("read_task_observations", {"task_id": "task", "font_query": "coverage",
                   **({"failure": {"reason": "无法读取字体。"}} if query_fails
                      else {"font_coverage": {"status": "missing_glyphs"}})})
    lookup["isError"] = query_fails
    reply, preview = project_business_result({"status": "settled", "answer": answer, "tool_results": [
        event("read_task_media_job", {"kind": "task_media_job", "media_job": job}),
        event("read_task_observations", {"task_id": "task", "timeline_version_id": "version",
              "observations": [{"job_id": "sample-job", "status": "succeeded", "stale": False, "result": observed}]}),
        lookup,
    ]})
    assert reply == answer
    assert preview["observation_review"] is True
    assert _safe_tool_result_summary("read_task_observations", lookup["result"], query_fails) == (
        "无法读取字体。" if query_fails else "指定字面缺少本次检查的部分字符。")
