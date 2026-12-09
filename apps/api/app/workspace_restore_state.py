"""Identify detached SQLite snapshots before opening a writable workspace."""
from contextlib import closing
from pathlib import Path
import sqlite3


DATABASE = "workspace.snapshot.sqlite3"
RESTORED_DATABASE = "studio.restored.sqlite3"
MANIFEST = "workspace-backup.json"
OFFLINE_APPLICATION_ID = 0x59414F52
RESTORE_ACTIVATION_EXIT = 78


class WorkspaceRestoreActivationRequired(RuntimeError):
    def __init__(self) -> None:
        super().__init__("此工程是离线还原副本，需要验证原工作区成员身份后才能接管。"
                         "可以先用工程备份校验命令查看版本和原作业。")


def mark_workspace_offline(connection: sqlite3.Connection) -> None:
    connection.execute(f"PRAGMA application_id={OFFLINE_APPLICATION_ID}")


def require_active_workspace(database_path: str) -> None:
    database = Path(database_path).expanduser().resolve()
    if not database.is_file():
        return
    # Older v1 backups have no application_id. Keep their original archive
    # and staging layouts offline as well.
    if database.name in (DATABASE, RESTORED_DATABASE) and (database.parent / MANIFEST).is_file():
        raise WorkspaceRestoreActivationRequired()
    # This marker is sealed in the database file. Reading it must not create
    # SQLite sidecars or change the offline copy.
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1", uri=True)) as connection:
        if connection.execute("PRAGMA application_id").fetchone()[0] == OFFLINE_APPLICATION_ID:
            raise WorkspaceRestoreActivationRequired()
