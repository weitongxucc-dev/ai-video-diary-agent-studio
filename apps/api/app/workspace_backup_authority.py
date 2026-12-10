"""Register and check provenance for an explicitly scoped host export."""

from contextlib import closing
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from app.auth import AuthPrincipal
from app.device_accounts import DeviceAccountService
from app.workspace_backup import BackupError, DATABASE, _entries, _read_db, _tables, create, inspect

SCOPE = "single_member_workspace_v1"


@dataclass(frozen=True)
class BackupFingerprint:
    snapshot_sha256: str
    manifest_sha256: str

    @classmethod
    def read(cls, root: Path) -> "BackupFingerprint":
        _, entries = _entries(root)
        return cls.from_entries(entries)

    @classmethod
    def from_entries(cls, entries) -> "BackupFingerprint":
        canonical = json.dumps(
            [asdict(entries[path]) for path in sorted(entries)],
            ensure_ascii=False, separators=(",", ":"), sort_keys=True,
        ).encode()
        return cls(entries[DATABASE].sha256, hashlib.sha256(canonical).hexdigest())


@dataclass(frozen=True)
class BackupProvenance:
    receipt_id: str
    member_id: str
    workspace_id: str
    source_device_id: str
    scope: str
    snapshot_sha256: str
    manifest_sha256: str

    @classmethod
    def parse(cls, rows: object, principal: AuthPrincipal, digest: BackupFingerprint) -> "BackupProvenance":
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            raise BackupError("尚无可核验的工程来源回执，副本保持离线。")
        try:
            result = cls(**rows[0])
            UUID(result.receipt_id)
            UUID(result.source_device_id)
        except (TypeError, ValueError, AttributeError, KeyError) as exc:
            raise BackupError("工程来源回执无效，副本保持离线。") from exc
        if (result.member_id, result.workspace_id, result.scope,
                result.snapshot_sha256, result.manifest_sha256) != (
                principal.user_id, principal.workspace_id, SCOPE,
                digest.snapshot_sha256, digest.manifest_sha256):
            raise BackupError("工程来源回执与当前成员、工作区或本地摘要不一致。")
        return result


def _same_account_actor(value: str, user_id: str) -> bool:
    try:
        kind, device, account = value.split(":")
        return kind == "account" and str(UUID(device)) == device and account == user_id
    except (ValueError, AttributeError):
        return False


def _require_single_member_database(database: Path, principal: AuthPrincipal) -> None:
    """The first portable scope cannot include another space or member's rows."""
    if not principal.authenticated or not principal.workspace_id or not principal.user_id:
        raise PermissionError("需要经认证的原工作区成员。")
    with closing(_read_db(database)) as conn:
        has_task = False
        for table in _tables(conn) - {"local_members"}:
            columns = {row[0] for row in conn.execute("SELECT name FROM pragma_table_info(?)", (table,))}
            quoted = '"' + table.replace('"', '""') + '"'
            if "workspace_id" in columns and conn.execute(
                f"SELECT 1 FROM {quoted} WHERE workspace_id IS NOT ? LIMIT 1",
                (principal.workspace_id,),
            ).fetchone():
                raise BackupError("当前数据库含其他工作区，无法登记单成员工程备份。")
            if "workspace_id" not in columns:
                continue
            for column in columns & {"owner_user_id", "member_id", "user_id"}:
                other_values = conn.execute(
                    f"SELECT DISTINCT {column} FROM {quoted} WHERE {column} IS NOT NULL AND {column}<>?",
                    (principal.user_id,),
                )
                # Device execution records use account:<device>:<user>. Only
                # the device component may differ from the member's stable ID.
                if any(column != "member_id" or not _same_account_actor(value, principal.user_id)
                       for value, in other_values):
                    raise BackupError("当前数据库含其他成员记录，无法登记单成员工程备份。")
            if table == "creation_tasks":
                has_task = conn.execute("SELECT 1 FROM creation_tasks LIMIT 1").fetchone() is not None
                if conn.execute(
                    "SELECT 1 FROM creation_tasks WHERE json_extract(payload, '$.owner_user_id') IS NOT ? LIMIT 1",
                    (principal.user_id,),
                ).fetchone():
                    raise BackupError("当前数据库含未登记给原成员的作品。")
        if not has_task:
            raise BackupError("当前工作区没有可登记的作品。")


def export_registered_backup(
    accounts: DeviceAccountService, principal: AuthPrincipal, *,
    database: Path, materials: Path, outputs: Path, destination: Path,
) -> tuple[dict, BackupProvenance]:
    accounts.require_workspace_access(principal)
    _require_single_member_database(database, principal)
    destination = destination.expanduser().absolute()
    if destination.parent != destination.parent.resolve() or destination.exists() or destination.is_symlink():
        raise BackupError("请选择父路径无符号链接且尚不存在的备份目录。")
    with TemporaryDirectory(prefix=".yaohe-backup-export-", dir=destination.parent) as temporary:
        staging = Path(temporary) / "archive"
        verified = create(database, materials, outputs, staging)
        # A concurrent source write can change the scope between the first
        # check and the backup. Only the sealed, private snapshot is published.
        _require_single_member_database(staging / DATABASE, principal)
        digest = BackupFingerprint.read(staging)
        rows = accounts.workspace_backup_receipt(principal, asdict(digest), register=True)
        receipt = BackupProvenance.parse(rows, principal, digest)
        if receipt.source_device_id != accounts.device_id:
            raise BackupError("登记回执不属于当前导出设备。")
        _publish(staging, destination)
    return verified, receipt


def _publish(staging: Path, destination: Path) -> None:
    if os.name == "nt":
        staging.rename(destination)  # Windows rename already refuses replacement.
        return
    # On POSIX only replace the empty directory this export has reserved.
    # mkdir first fails if another export or the user has created the target.
    destination.mkdir(mode=0o700)
    reserved = destination.stat()
    try:
        staging.rename(destination)
    except OSError:
        try:
            if os.path.samestat(destination.lstat(), reserved):
                destination.rmdir()
        except OSError:
            # Another actor may now own the path or have written new files.
            pass
        raise


def verify_registered_backup(
    accounts: DeviceAccountService, principal: AuthPrincipal, root: Path,
) -> tuple[dict, BackupProvenance]:
    accounts.require_workspace_access(principal)
    verified = inspect(root)
    _require_single_member_database(root / DATABASE, principal)
    digest = BackupFingerprint.read(root)
    rows = accounts.workspace_backup_receipt(principal, asdict(digest))
    return verified, BackupProvenance.parse(rows, principal, digest)
