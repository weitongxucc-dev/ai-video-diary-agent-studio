"""Verify task-scoped restoration of evidence-bound source files."""
import json


def asset_bindings(source, asset_id):
    return [item for item in source["selections"] if item["asset_id"] == asset_id]


def analysis_proof(conn, workspace_id, asset_id, digest, originals):
    """A digest must come from the exact analysis that supplied every selected segment."""
    analysis_ids = []
    for binding in originals:
        evidence = binding["evidence"]
        row = conn.execute(
            "SELECT source_revision, source_digest FROM material_analysis_runs "
            "WHERE workspace_id=? AND asset_id=? AND id=? AND status IN ('partial','succeeded')",
            (workspace_id, asset_id, evidence["analysis_version"]),
        ).fetchone()
        if (row is None or row[1] != digest or json.loads(row[0]) != binding["file_signature"]
                or evidence["source_revision"] != binding["file_signature"]):
            return None
        analysis_ids.append(evidence["analysis_version"])
    return analysis_ids


def revised_selection(selection, original, asset, signature):
    current = {**selection, "asset_updated_at": asset.updated_at.isoformat(), "file_signature": signature}
    if "source_adoption_id" not in original:
        # Older split clips may reference the hash of the immutable original selection.
        current["original_asset_updated_at"] = original["asset_updated_at"]
    return current


def evidence_binding_matches(conn, *, workspace_id, task_id, plan_id, member_id, source_event_id, original, current):
    if ({k: v for k, v in original.items() if k != "selections"} !=
            {k: v for k, v in current.items() if k != "selections"}
            or len(original["selections"]) != len(current.get("selections", []))):
        return False
    changed = set()
    for before, after in zip(original["selections"], current["selections"], strict=True):
        if before == after:
            continue
        expected = {**before, "asset_updated_at": after["asset_updated_at"], "file_signature": after["file_signature"]}
        if "source_adoption_id" not in before:
            expected["original_asset_updated_at"] = before["asset_updated_at"]
        if expected != after:
            return False
        changed.add(before["asset_id"])
    for asset_id in changed:
        originals = asset_bindings(original, asset_id)
        revised = asset_bindings(current, asset_id)
        rows = conn.execute(
            "SELECT payload_json FROM task_events WHERE workspace_id=? AND task_id=? "
            "AND event_type='source_revision_recovered' AND json_extract(payload_json,'$.source_event_id')=? "
            "AND json_extract(payload_json,'$.receipt.asset_id')=?",
            (workspace_id, task_id, source_event_id, asset_id),
        )
        for row in rows:
            event = json.loads(row[0])
            if (event["member_id"] == member_id and event["receipt"]["plan_id"] == plan_id
                    and event["original_source_media"] == originals and event["source_media"] == revised
                    and analysis_proof(conn, workspace_id, asset_id, event["proof"]["sha256"], originals)
                    == event["proof"]["analysis_ids"]):
                break
        else:
            return False
    return True


def validate_montage(montage, selections):
    from app.creation.source_task_use_case import evidence_window_for_clip

    if (montage.script_id is not None or not montage.clips
            or any(clip.person_render_id or evidence_window_for_clip(selections, clip) is None for clip in montage.clips)):
        raise PermissionError("无法唯一核实镜头采用的证据区间，或镜头已超出该区间")
    for track in montage.audio_timeline.tracks if montage.audio_timeline else ():
        for clip in track.clips:
            matching = [item for item in selections if item["source_ref"] == clip.source_ref]
            if matching and not any(item["preserve_audio"] and item["source_start_seconds"] <= clip.source_start_ms / 1000
                    < clip.source_end_ms / 1000 <= item["source_end_seconds"] for item in matching):
                raise PermissionError("音轨超出已采用的原声区间")


def resolve_render_sources(repo, conn, task, plan, actor, montage):
    from app.creation.source_task_use_case import SourceTaskConflict, resolve_evidence_source
    from app.creation_execution import CreationExecutionActor

    if not isinstance(actor, CreationExecutionActor):
        raise PermissionError("采用的源视频需要当前制作成员")
    reader = actor.user_id or actor.member_id
    source = plan.source_media
    selections = source["selections"]
    validate_montage(montage, selections)
    restored = any(item.get("evidence", {}).get("source_revision")
                   and item["evidence"]["source_revision"] != item["file_signature"] for item in selections)
    if restored:
        rows = conn.execute(
            "SELECT id,payload_json FROM task_events WHERE workspace_id=? AND task_id=? AND event_type='source_task_created'",
            (task.workspace_id, task.id),
        ).fetchall()
        if len(rows) != 1:
            raise SourceTaskConflict("缺少唯一的原片采用回执，无法验证复核绑定")
        original = json.loads(rows[0][1])["receipt"]["source_media"]
        if not evidence_binding_matches(conn, workspace_id=task.workspace_id, task_id=task.id, plan_id=plan.id,
                member_id=task.owner_user_id, source_event_id=rows[0][0], original=original, current=source):
            raise SourceTaskConflict("当前作品缺少与原片一致的复核回执")
    return {item["source_ref"]: resolve_evidence_source(repo, task.workspace_id, reader, item, connection=conn,
        verified_analysis_revision=item["evidence"]["source_revision"] if restored else None)[3] for item in selections}
