from uuid import uuid4

from app import main
from test_montage_pipeline import person_render_edit_state as person_render_edit_state


def test_manual_draft_allows_preview_and_requires_new_turn_to_apply(request):
    state = request.getfixturevalue("person_render_edit_state")
    path = f"/api/creation-tasks/{state.task.id}"
    assert state.client.post(path + "/timeline/initialize").status_code == 200
    task = state.client.get(path).json()["task"]
    repo = main.conversation_repo
    ws, member = state.workspace_id, state.member.member_id
    chat = repo.create(ws, member, "task", state.task.id)
    message = "在播放头插入这段已审核素材"
    base = {"timeline_version_id": task["current_timeline_version_id"], "timeline_sequence": task["timeline_sequence"]}
    def turn(protect):
        draft = repo.save_draft(chat["id"], ws, member, message, repo.get(chat["id"], ws, member)["draft_version"])
        context = {"kind": "task", "task_id": state.task.id, "stage": "montage",
                   "selected_object_refs": [], "target_snapshot": base}
        if protect:
            context["protect_manual_timeline_draft"] = True
        value, fresh = repo.create_turn_idempotent(chat["id"], ws, member, message, str(uuid4()),
                                                  draft["draft_version"], request_context=context)
        assert fresh
        return value["id"]
    def action(turn_id):
        return {"assistant_turn_id": turn_id, "request_id": str(uuid4()), "operation_type": "InsertClipAtPlayhead",
                "asset_id": "asset_1", "segment_id": "segment_1", "source_start_seconds": 10.125,
                "source_end_seconds": 11.25, "playhead_seconds": 2,
                "expected_timeline_version_id": base["timeline_version_id"], "expected_timeline_sequence": base["timeline_sequence"]}
    blocked_turn = turn(True)
    preview = state.client.post(path + "/edits/exact/preview?draft=true", json=action(blocked_turn))
    assert preview.status_code == 200, preview.text
    original = action(blocked_turn)
    blocked = state.client.post(path + "/edits/exact", json=original)
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["detail"]["error"] == "manual_timeline_draft_pending"
    assert state.client.get(path).json()["task"]["current_timeline_version_id"] == base["timeline_version_id"]
    record = state.client.get(path + "/assistant/edit-requests/" + original["request_id"] + "?phase=apply")
    assert record.status_code == 200 and record.json()["result"]["detail"]["submission_effect"] == "not_submitted"
    repo.finish_turn(blocked_turn, "completed", "已保留手动输入")
    adopted = state.client.post(path + "/edits/exact", json=action(turn(False)))
    assert adopted.status_code == 200, adopted.text
    assert adopted.json()["operation"]["result_version_id"] != base["timeline_version_id"]
