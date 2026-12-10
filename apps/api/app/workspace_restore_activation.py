"""Prepare an activated working copy under a verified target device."""

from contextlib import closing
from dataclasses import asdict
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from app.workspace_backup import BackupError, _build_restored_database, _entries, _under, restore
from app.workspace_backup_authority import BackupFingerprint, verify_registered_backup
from app.workspace_restore_state import (
    ACTIVE_RESTORE_APPLICATION_ID,
    require_active_workspace,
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
    if connection.execute("PRAGMA application_id").fetchone()[0] != ACTIVE_RESTORE_APPLICATION_ID:
        return None
    if event.get("operation") != "media_script_preview" or event.get("result_kind") != "graphic_source":
        return None
    arguments = event.get("arguments", {})
    payload = arguments.get("payload", {})
    if payload.get("input_refs") != [] or event.get("resources", {}).get("input_count") != 0:
        return None
    binding = json.loads(connection.execute(
        "SELECT payload FROM workspace_restore_activation WHERE id=1",
    ).fetchone()[0])
    if (binding["workspace_id"], binding["member_id"], binding["source_device_id"]) != (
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
