"""Recognize sealed waveform requests superseded by a later formal timeline."""
from __future__ import annotations

import json
import sqlite3


def is_obsolete_waveform_request(conn: sqlite3.Connection, request_id: str) -> bool:
    """Verify an interrupted preview's original business facts in the prior DB snapshot."""
    row = conn.execute("""
        SELECT r.workspace_id, r.member_id, j.task_id, r.input_digest,
               r.resources_json, submitted.payload_json, t.payload, a.identity_json,
               a.allowed_operations_json
        FROM device_work_requests r
        JOIN job_runs j ON j.workspace_id=r.workspace_id AND j.id=r.owner_id
        JOIN creation_tasks t ON t.workspace_id=j.workspace_id AND t.id=j.task_id
        JOIN task_events submitted ON submitted.id='event_' || j.id || '_start'
            AND submitted.workspace_id=j.workspace_id AND submitted.task_id=j.task_id
            AND submitted.job_id=j.id AND submitted.event_type='task_media_submitted'
        JOIN task_authorizations a ON a.workspace_id=j.workspace_id AND a.task_id=j.task_id
        WHERE r.id=? AND j.kind='creation_task_media' AND j.status='interrupted'
        AND j.progress=0 AND j.output_refs_json='[]'
        AND r.input_digest=j.input_digest AND r.unit_key='task_media:' || j.input_digest
        AND a.issued_at IS NOT NULL AND a.verified_at IS NOT NULL
        AND a.last_verdict='ready' AND a.revoked_at IS NULL
        AND NOT EXISTS (
            SELECT 1 FROM artifact_records out
            WHERE out.workspace_id=j.workspace_id AND out.producer_job_id=j.id
        )
        AND NOT EXISTS (
            SELECT 1 FROM task_events out
            WHERE out.workspace_id=j.workspace_id AND out.job_id=j.id
            AND out.event_type IN ('task_media_result', 'task_media_verified')
        )
        AND EXISTS (
            SELECT 1 FROM task_events interrupted
            WHERE interrupted.workspace_id=j.workspace_id AND interrupted.task_id=j.task_id
            AND interrupted.job_id=j.id AND interrupted.event_type='creation_execution_stage'
            AND json_extract(interrupted.payload_json, '$.status')='interrupted'
            AND json_extract(interrupted.payload_json, '$.stage')='task_media'
            AND json_extract(interrupted.payload_json, '$.request_id')=r.id
            AND json_extract(interrupted.payload_json, '$.permit_generation')=r.last_grant_generation
            AND json_type(interrupted.payload_json, '$.permit_retained')='false'
            AND json_extract(interrupted.payload_json, '$.reason')='task_authorization_unavailable'
        )
    """, (request_id,)).fetchone()
    if row is None:
        return False

    from app.creation_execution import CreationExecutionActor
    from app.task_audio import media_digest

    workspace, member, task_id, digest, resources_json, start_json, task_json, identity_json, operations_json = row
    try:
        start, resources, task = json.loads(start_json), json.loads(resources_json), json.loads(task_json)
        identity = json.loads(identity_json)
        operations = json.loads(operations_json)
        if not all(isinstance(item, dict) for item in (start, resources, task, identity)):
            return False
        actor = CreationExecutionActor.from_event(workspace, start)
        if (actor.member_id != member or identity != {"workspace_id": workspace, **actor.identity_payload()}
                or task.get("owner_user_id") != (actor.user_id or actor.member_id)
                or not isinstance(operations, list) or "task_media" not in operations):
            return False
        if (start.get("operation") != "audio_waveform" or start.get("result_kind") != "waveform"
                or resources.get("kind") != "task_audio" or resources.get("execution_mode") != "cpu_ffmpeg"
                or start.get("resources") != resources or start.get("input_digest") != digest
                or media_digest({key: value for key, value in start.items() if key != "input_digest"}) != digest):
            return False
        facts = start.get("input_facts")
        if not isinstance(facts, dict):
            return False
        base, head = facts.get("base_version_id"), task.get("current_timeline_version_id")
    except (KeyError, TypeError, ValueError):
        return False
    if not all(isinstance(version, str) and version for version in (base, head)) or base == head:
        return False

    # Formal undo/redo publishes a new child, even when its contents match an old version.
    return conn.execute("""
        WITH RECURSIVE history(id, parent_version_id, sequence) AS (
            SELECT id, parent_version_id, sequence FROM timeline_versions
            WHERE workspace_id=? AND task_id=? AND id=? AND candidate_id IS NULL
            UNION ALL
            SELECT version.id, version.parent_version_id, version.sequence
            FROM timeline_versions version JOIN history ON version.id=history.parent_version_id
            WHERE version.workspace_id=? AND version.task_id=? AND version.candidate_id IS NULL
            AND version.sequence < history.sequence
        )
        SELECT 1 FROM history WHERE id=? LIMIT 1
    """, (workspace, task_id, head, workspace, task_id, base)).fetchone() is not None
