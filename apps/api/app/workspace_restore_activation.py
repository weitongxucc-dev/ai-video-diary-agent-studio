"""Prepare an activated working copy under a verified target device."""

from contextlib import closing
from dataclasses import asdict
from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from app.workspace_backup import BackupError, DATABASE, _build_restored_database, _entries, _metadata, _read_db, _under, restore
from app.workspace_backup_authority import BackupFingerprint, verify_registered_backup
from app.workspace_restore_state import (
    ACTIVE_RESTORE_APPLICATION_ID,
    require_active_workspace,
    restore_activation_record,
    restore_activation_seal,
)

ACTIVATED_DATABASE = "studio.activated.sqlite3"


def activate_registered_restore(
    accounts, principal, credential, issuer: str, *,
    archive: Path, destination: Path, receipt_id: str,
) -> dict:
    status, provenance = verify_registered_backup(accounts, principal, archive)
    if status["status"] != "verified":
        raise BackupError("请先校验备份并重连缺失原件，再接管。")
    if provenance.receipt_id != receipt_id or credential.device_id != accounts.device_id:
        raise BackupError("接管确认与已核验的回执或目标设备不匹配。")

    destination = destination.expanduser().absolute()
    active = destination / ACTIVATED_DATABASE
    result = {"status": "activated", "database": str(active), "receipt_id": receipt_id,
              "materials": str(destination / "materials"), "outputs": str(destination / "outputs")}
    if active.exists():
        existing = require_active_workspace(
            str(active), issuer=issuer, device_id=credential.device_id, device_proof=credential.proof,
        )
        if not existing or existing["receipt_id"] != receipt_id:
            raise BackupError("目标目录已有其他接管，原文件保持。")
        return result

    restored = restore(archive, destination, allow_staged=True)
    if restored["status"] != "verified":
        raise BackupError("离线还原尚未完成，工程未接管。")
    _, entries = _entries(destination)
    if BackupFingerprint.from_entries(entries) != BackupFingerprint(
        provenance.snapshot_sha256, provenance.manifest_sha256,
    ):
        raise BackupError("接管过程中备份内容已变化，工程未接管。")
    _under(destination, "outputs").mkdir(exist_ok=True)
    fields = {**asdict(provenance), "issuer": issuer, "target_device_id": credential.device_id}
    payload = json.dumps(fields, sort_keys=True, separators=(",", ":"))

    with TemporaryDirectory(prefix=".restore-activation-", dir=destination) as working:
        pending = Path(working) / ACTIVATED_DATABASE
        _build_restored_database(destination, pending, entries)
        with closing(sqlite3.connect(pending)) as connection, connection:
            connection.execute("PRAGMA trusted_schema=OFF")
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("""CREATE TABLE workspace_restore_activation (
                id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL, seal TEXT NOT NULL
            )""")
            connection.execute("""CREATE TABLE workspace_restore_requests (
                request_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, owner_id TEXT NOT NULL,
                original_member_id TEXT, released_at TEXT
            )""")
            connection.execute("""INSERT INTO workspace_restore_requests (request_id,workspace_id,owner_id,original_member_id)
                SELECT id,workspace_id,owner_id,member_id FROM device_work_requests
                WHERE state IN ('waiting','blocked','granted','yield_requested')""")
            # The offline snapshot never carries the old host permit or its
            # bearer. An activated host starts with the schema's free permit.
            connection.execute("INSERT INTO device_permit (id) VALUES (1)")
            connection.execute("INSERT INTO workspace_restore_activation VALUES (1,?,?)",
                               (payload, restore_activation_seal(payload, active, credential.proof, sealed_file=pending)))
            connection.execute(f"PRAGMA application_id={ACTIVE_RESTORE_APPLICATION_ID}")
        try:
            os.link(pending, active)
        except FileExistsError:
            existing = require_active_workspace(
                str(active), issuer=issuer, device_id=credential.device_id, device_proof=credential.proof,
            )
            if not existing or existing["receipt_id"] != receipt_id:
                raise BackupError("目标目录已有其他接管，原文件保持。") from None
    return result


def restored_portable_media_binding(connection, job, event) -> dict | None:
    """Read the narrow destination binding without rewriting source execution facts."""
    if event.get("operation") != "media_script_preview" or event.get("result_kind") != "graphic_source":
        return None
    arguments = event.get("arguments", {})
    payload = arguments.get("payload", {})
    if payload.get("input_refs") != [] or event.get("resources", {}).get("input_count") != 0:
        return None
    binding = restore_activation_record(connection)
    if binding is None or (binding["workspace_id"], binding["member_id"], binding["source_device_id"]) != (
            job.workspace_id, event.get("user_id"), event.get("device_id")):
        return None
    held = connection.execute(
        """SELECT request_id,released_at FROM workspace_restore_requests
           WHERE workspace_id=? AND owner_id=? AND original_member_id=?""",
        (job.workspace_id, job.id, event.get("member_id")),
    ).fetchall()
    if len(held) != 1:
        return None
    return {**binding, "request_id": held[0][0], "released_at": held[0][1],
            "original_uuid": arguments.get("_typed_source", {}).get("request_id")}


def released_portable_media_request_ids(repository) -> frozenset[str]:
    """Find already released, unattempted originals that can enter normal admission."""
    from app.task_audio import TASK_MEDIA_KIND

    with repository._connect() as connection:
        rows = connection.execute(
            """
            SELECT j.*, r.id AS restored_request_id, e.payload_json AS start_payload
            FROM workspace_restore_requests h
            JOIN device_work_requests r ON r.id=h.request_id
                AND r.workspace_id=h.workspace_id AND r.owner_id=h.owner_id
                AND r.member_id=h.original_member_id
            JOIN job_runs j ON j.workspace_id=r.workspace_id AND j.id=r.owner_id
                AND j.input_digest=r.input_digest
            JOIN task_events e ON e.workspace_id=j.workspace_id AND e.job_id=j.id AND e.task_id=j.task_id
                AND e.id='event_' || j.id || '_start' AND e.event_type='task_media_submitted'
            WHERE h.released_at IS NOT NULL AND r.owner_type='creation_job' AND json_valid(e.payload_json)
                AND r.unit_key='task_media:' || j.input_digest
                AND r.state IN ('waiting', 'blocked') AND r.last_grant_generation IS NULL
                AND j.kind=? AND j.status='queued' AND j.attempt=0
            """,
            (TASK_MEDIA_KIND,),
        )
        requests = set()
        for row in rows:
            job = repository.job_records.job_run_from_row(row)
            event = json.loads(row["start_payload"])
            if not isinstance(event, dict):
                continue
            binding = restored_portable_media_binding(connection, job, event)
            if binding is not None and binding["original_uuid"] and binding["request_id"] == row["restored_request_id"]:
                requests.add(binding["request_id"])
        return frozenset(requests)


def released_before_foreign_observation(database: Path, binding, authorization) -> bool:
    """Recognize one old destination observation of an already released source grant.

    A matching, still-authorized predecessor must exist in the exact sealed
    snapshot. Neither the working authorization nor its audit is rewritten.
    """
    released = binding.get("released_at")
    if (not released or binding["source_device_id"] == binding["target_device_id"]
            or authorization.last_verdict != "unauthorized"
            or authorization.revoked_at is None or authorization.revoked_at != authorization.last_checked_at
            or authorization.identity.get("device_id") != binding["source_device_id"]
            or authorization.identity.get("user_id") != binding["member_id"]):
        return False
    try:
        if authorization.revoked_at < datetime.fromisoformat(released):
            return False
        snapshot = _under(database.parent, DATABASE)
        before = snapshot.stat()
        if _metadata(snapshot)[0] != binding["snapshot_sha256"]:
            return False
        with closing(_read_db(snapshot)) as conn:
            expected = conn.execute(
                """SELECT id,revision,identity_json,goal_revision,allowed_operations_json,
                          issued_at,verified_at,expires_at
                   FROM task_authorizations WHERE workspace_id=? AND task_id=?
                   AND revoked_at IS NULL AND last_verdict='ready'""",
                (authorization.workspace_id, authorization.task_id),
            ).fetchone()
        after = snapshot.stat()
        if expected is None or (before.st_dev, before.st_ino, before.st_mtime_ns, before.st_size) != (
                after.st_dev, after.st_ino, after.st_mtime_ns, after.st_size):
            return False
        return (
            expected[:2] == (authorization.id, authorization.revision - 1)
            and json.loads(expected[2]) == authorization.identity
            and expected[3] == authorization.goal_revision
            and tuple(json.loads(expected[4])) == authorization.allowed_operations
            and "task_media" in authorization.allowed_operations
            and tuple(datetime.fromisoformat(value) if value is not None else None for value in expected[5:])
            == (authorization.issued_at, authorization.verified_at, authorization.expires_at)
        )
    except (BackupError, OSError, sqlite3.Error, ValueError, TypeError):
        return False
