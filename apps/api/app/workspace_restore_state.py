"""Identify detached SQLite snapshots before opening a writable workspace."""
from contextlib import closing
import hashlib
import hmac
import json
from pathlib import Path
import sqlite3


DATABASE = "workspace.snapshot.sqlite3"
RESTORED_DATABASE = "studio.restored.sqlite3"
MANIFEST = "workspace-backup.json"
OFFLINE_APPLICATION_ID = 0x59414F52
ACTIVE_RESTORE_APPLICATION_ID = 0x59414F41
RESTORE_ACTIVATION_EXIT = 78


def graphic_file_revision(stat_result):
    return (stat_result.st_size, stat_result.st_mtime_ns, stat_result.st_ctime_ns,
            stat_result.st_dev, stat_result.st_ino)


def restored_graphic_file(connection, record, transform_id):
    if connection.execute("PRAGMA application_id").fetchone()[0] not in {
        OFFLINE_APPLICATION_ID, ACTIVE_RESTORE_APPLICATION_ID,
    } or connection.execute(
        "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='workspace_restore_graphic_files'"
    ).fetchone() is None:
        return None
    row = connection.execute(
        """SELECT target_path,size_bytes,mtime_ns,ctime_ns,device,inode
           FROM workspace_restore_graphic_files
           WHERE workspace_id=? AND task_id=? AND artifact_id=? AND transform_id=?
             AND logical_ref=? AND sha256=?""",
        (record.workspace_id, record.task_id, record.id, transform_id, record.logical_ref, record.sha256),
    ).fetchone()
    return tuple(row) if row is not None else None


class WorkspaceRestoreActivationRequired(RuntimeError):
    def __init__(self, detail: str | None = None) -> None:
        super().__init__(detail or "此工程是离线还原副本，需要验证原工作区成员身份后才能接管。"
                         "可以先用工程备份校验命令查看版本和原作业。")


def mark_workspace_offline(connection: sqlite3.Connection) -> None:
    connection.execute(f"PRAGMA application_id={OFFLINE_APPLICATION_ID}")


def restore_activation_seal(
    payload: str, database: Path, device_proof: str, *, sealed_file: Path | None = None,
) -> str:
    identity = (sealed_file or database).stat()
    document = json.dumps(["workspace-restore-activation/v1", str(database.resolve()),
                           identity.st_dev, identity.st_ino, payload],
                          ensure_ascii=False, separators=(",", ":")).encode()
    return hmac.digest(bytes.fromhex(device_proof), document, hashlib.sha256).hex()


def require_active_workspace(
    database_path: str, *, issuer: str | None = None, device_id: str | None = None,
    device_proof: str | None = None,
) -> dict | None:
    database = Path(database_path).expanduser().resolve()
    if not database.is_file():
        return None
    # Older v1 backups have no application_id. Keep their original archive
    # and staging layouts offline as well.
    if database.name in (DATABASE, RESTORED_DATABASE) and (database.parent / MANIFEST).is_file():
        raise WorkspaceRestoreActivationRequired()
    # This marker is sealed in the database file. Reading it must not create
    # SQLite sidecars or change the offline copy.
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1", uri=True)) as connection:
        application_id = connection.execute("PRAGMA application_id").fetchone()[0]
        if application_id == OFFLINE_APPLICATION_ID:
            raise WorkspaceRestoreActivationRequired()
        if application_id != ACTIVE_RESTORE_APPLICATION_ID:
            return None
        if not issuer or not device_id or not device_proof:
            raise WorkspaceRestoreActivationRequired()
        try:
            row = connection.execute("SELECT payload, seal FROM workspace_restore_activation WHERE id=1").fetchone()
            if row is None or not hmac.compare_digest(row[1], restore_activation_seal(row[0], database, device_proof)):
                raise WorkspaceRestoreActivationRequired()
            fields = json.loads(row[0])
        except (sqlite3.Error, TypeError, ValueError) as exc:
            raise WorkspaceRestoreActivationRequired() from exc
        if fields.get("issuer") != issuer or fields.get("target_device_id") != device_id:
            raise WorkspaceRestoreActivationRequired()
        return fields


def request_held_for_restore(connection: sqlite3.Connection, request_id: str) -> bool:
    if connection.execute("PRAGMA application_id").fetchone()[0] != ACTIVE_RESTORE_APPLICATION_ID:
        return False
    return connection.execute(
        "SELECT 1 FROM workspace_restore_requests WHERE request_id=? AND released_at IS NULL",
        (request_id,),
    ).fetchone() is not None


def restore_activation_record(connection: sqlite3.Connection) -> dict | None:
    if connection.execute("PRAGMA application_id").fetchone()[0] != ACTIVE_RESTORE_APPLICATION_ID:
        return None
    row = connection.execute("SELECT payload FROM workspace_restore_activation WHERE id=1").fetchone()
    if row is None:
        raise WorkspaceRestoreActivationRequired()
    return json.loads(row[0])
