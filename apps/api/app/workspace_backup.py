"""Offline engineering backup and recovery, independent of workspace relocation."""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import stat
import sys
import tempfile

from app.database_migrations import PRODUCTION_SCHEMA_VERSION
from app.knowledge_file_store import KnowledgeFileStore
from app.materials.source_files import MaterialSourceFileAccess
from app.workspace_restore_state import DATABASE, MANIFEST, RESTORED_DATABASE, graphic_file_revision, mark_workspace_offline

FORMAT = "yaohe-workspace-backup/v1"
SHA256 = re.compile(r"[0-9a-f]{64}")
SESSION_TABLES = ("device_permit", "companion_pairing_tickets")
RECONNECTABLE = ("materials/", "originals/knowledge/")


class BackupError(ValueError):
    pass


@dataclass(frozen=True)
class Entry:
    path: str
    sha256: str
    size: int
    missing: bool = False

    def __post_init__(self):
        relative = PurePosixPath(self.path)
        if (relative.is_absolute() or relative.as_posix() != self.path or ".." in relative.parts
                or "\\" in self.path or ":" in self.path or not relative.parts):
            raise BackupError(f"备份条目路径无效：{self.path}")
        if type(self.size) is not int or self.size < 0 or not SHA256.fullmatch(self.sha256):
            raise BackupError(f"备份条目的摘要或大小无效：{self.path}")
        if type(self.missing) is not bool:
            raise BackupError(f"备份条目状态无效：{self.path}")


def _read_db(path: Path):
    if not path.is_file() or path.is_symlink():
        raise BackupError("工程数据库必须是现有普通文件。")
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    conn.execute("PRAGMA trusted_schema=OFF")
    return conn


def _tables(conn):
    return {row[0] for row in conn.execute("SELECT name FROM sqlite_schema WHERE type='table'")}


def _check_db(conn):
    required = {"creation_tasks", "timeline_versions", "job_runs", "material_assets",
                "material_ingestion_binding", "material_ingestion_files", "artifact_records", "local_members",
                "production_schema_migrations"}
    if not required.issubset(_tables(conn)):
        raise BackupError("工程数据库缺少必要的生产登记。")
    schema = conn.execute("SELECT MAX(version) FROM production_schema_migrations").fetchone()[0]
    if schema is None or schema > PRODUCTION_SCHEMA_VERSION:
        raise BackupError("当前版本无法读取此工程数据库。")
    if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
        raise BackupError("工程数据库完整性校验失败。")


def _identity_fields(conn):
    known = {"local_members": {"token"}, "device_permit": {"token_hash"},
             "companion_pairing_tickets": {"token_sha256"}}
    present = set()
    for table in _tables(conn):
        columns = {row[0] for row in conn.execute("SELECT name FROM pragma_table_info(?)", (table,))}
        credential_fields = {col for col in columns
                             if re.search(r"token|credential|password|api_key|secret", col, re.IGNORECASE)}
        if credential_fields - known.get(table, set()):
            raise BackupError("数据库包含本版本尚未识别的凭据字段。")
        if credential_fields:
            present.add(table)
    return present


def _scrub_identity(conn):
    # Keep stable member IDs and roles. A subsequent explicit identity binding
    # belongs to the host. The copy cannot use the source sessions.
    fields = _identity_fields(conn)
    for table in SESSION_TABLES:
        if table in fields:
            conn.execute(f"DELETE FROM {table}")
    if "local_members" in fields:
        conn.execute("UPDATE local_members SET token=NULL")
    conn.execute("DROP TABLE IF EXISTS workspace_restore_activation")
    conn.execute("DROP TABLE IF EXISTS workspace_restore_requests")
    conn.execute("DROP TABLE IF EXISTS workspace_restore_graphic_files")


def _snapshot(source: Path, target: Path):
    # VACUUM INTO produces a compact copy without deleted credential pages.
    # The temporary SQLite backup is restricted and never becomes a bundle entry.
    with tempfile.TemporaryDirectory(prefix=".yaohe-private-snapshot-", dir=target.parent.parent) as scratch:
        with closing(_read_db(source)) as origin, closing(
            sqlite3.connect(Path(scratch) / "database.sqlite3")
        ) as copy:
            origin.backup(copy)
            _check_db(copy)
            with copy:
                copy.execute("PRAGMA trusted_schema=OFF")
                _scrub_identity(copy)
                mark_workspace_offline(copy)
            copy.execute("VACUUM INTO ?", (str(target),))
    target.chmod(0o600)


def _under(root: Path, relative: str) -> Path:
    path = root
    for part in PurePosixPath(relative).parts:
        path = path / part
        if path.is_symlink():
            raise BackupError(f"备份路径包含符号链接：{relative}")
    return path


def _metadata(path: Path) -> tuple[str, int]:
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise BackupError("备份中只允许普通文件。")
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    after = path.lstat()
    if (before.st_ino, before.st_ctime_ns, before.st_mtime_ns, before.st_size) != (
        after.st_ino, after.st_ctime_ns, after.st_mtime_ns, after.st_size
    ):
        raise BackupError("正在校验的文件发生变化，请重试。")
    return digest, before.st_size


def _copy(source: Path, target: Path, entry: Entry) -> None:
    if _metadata(source) != (entry.sha256, entry.size):
        raise BackupError(f"文件不是备份登记的原修订：{entry.path}")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".checking-", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            with source.open("rb") as original:
                shutil.copyfileobj(original, stream, 1024 * 1024)
            stream.flush()
            os.fsync(stream.fileno())
            if _metadata(temporary) != (entry.sha256, entry.size):
                raise BackupError(f"文件复制时发生变化：{entry.path}")
            # Refuse to overwrite a file if two recovery commands race.
            os.link(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)


def _catalog(conn):
    binding = conn.execute("SELECT library_path FROM material_ingestion_binding WHERE id=1").fetchone()
    material_root = Path(binding[0]) if binding else None
    rows = conn.execute("""
        SELECT file_path, completed_digest, size_bytes, state FROM material_ingestion_files
        UNION ALL
        SELECT a.file_path, NULL, NULL, NULL
        FROM material_assets a WHERE NOT EXISTS (
            SELECT 1 FROM material_ingestion_files f
            WHERE f.workspace_id=a.workspace_id AND f.file_path=a.file_path
        )
        ORDER BY file_path
    """)
    entries = []
    for raw, digest, size, state in rows:
        if material_root is None:
            raise BackupError("工程有素材，但未登记素材根。")
        try:
            relative = Path(raw).relative_to(material_root).as_posix()
        except ValueError as exc:
            raise BackupError("登记的素材路径在素材根之外。") from exc
        if not digest or state != "ready":
            raise BackupError(f"素材没有已完成的摘要，请先在素材库补测：{relative}")
        entries.append(Entry(f"materials/{relative}", digest, size))
    for logical, digest, size in conn.execute(
        "SELECT DISTINCT logical_ref, sha256, size_bytes FROM artifact_records ORDER BY logical_ref"
    ):
        entries.append(Entry(f"outputs/{logical}", digest, size))
    if "knowledge_original_files" in _tables(conn):
        for workspace, owner, digest, size in conn.execute(
            "SELECT workspace_id, owner_user_id, content_hash, size_bytes FROM knowledge_original_files"
        ):
            scope = KnowledgeFileStore.scope(workspace, owner)
            entries.append(Entry(f"originals/knowledge/{scope}/{digest}", digest, size))
    if len({entry.path for entry in entries}) != len(entries):
        raise BackupError("工程存在互相冲突的文件登记。")
    return material_root, entries


def _reserve(destination: Path) -> None:
    parent = destination.parent.absolute()
    if parent != parent.resolve():
        raise BackupError("新目录的父路径不能经过符号链接。")
    destination.mkdir(mode=0o700)


def create(database: Path, materials: Path, outputs: Path, destination: Path):
    database, materials, outputs = (path.expanduser().absolute() for path in (database, materials, outputs))
    destination = destination.expanduser().absolute()
    if any(destination.resolve().is_relative_to(root.resolve()) for root in (materials, outputs)):
        raise BackupError("备份目录不能位于源素材或产物目录下。")
    for root in (materials, outputs):
        if not root.is_dir() or root.resolve() != root:
            raise BackupError("素材和产物根目录必须存在且不能经过符号链接。")
    _reserve(destination)
    _snapshot(database, destination / DATABASE)
    db_hash, db_size = _metadata(destination / DATABASE)
    entries = [Entry(DATABASE, db_hash, db_size)]
    with closing(_read_db(destination / DATABASE)) as conn:
        material_root, catalog = _catalog(conn)
        if material_root is not None and material_root != materials:
            raise BackupError("素材根目录与该数据库登记的绑定不一致。")
    roots = {"materials": materials, "outputs": outputs}
    for entry in catalog:
        group, relative = entry.path.split("/", 1)
        source = (_under(database.parent, entry.path) if group == "originals"
                  else _under(roots[group], relative))
        if entry.path.startswith(RECONNECTABLE) and not source.exists():
            entry = Entry(entry.path, entry.sha256, entry.size, missing=True)
        else:
            _copy(source, _under(destination, entry.path), entry)
        entries.append(entry)
    _write_manifest(destination, entries, kind="backup")
    return inspect(destination)


def _write_manifest(root: Path, entries: list[Entry], *, kind: str):
    descriptor = os.open(root / MANIFEST, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump({"format": FORMAT, "kind": kind, "entries": [asdict(entry) for entry in entries]},
                  stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())


def _entries(root: Path):
    if root.is_symlink() or not root.is_dir():
        raise BackupError("备份目录不存在或不是受支持的普通目录。")
    manifest_path = _under(root, MANIFEST)
    if not manifest_path.is_file():
        raise BackupError("备份清单缺失，该目录不完整。")
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BackupError("备份清单无法读取。") from exc
    if (not isinstance(data, dict) or data.get("format") != FORMAT
            or data.get("kind") not in ("backup", "staged_restore") or not isinstance(data.get("entries"), list)):
        raise BackupError("备份清单格式不受支持。")
    entries = {}
    for raw in data["entries"]:
        if not isinstance(raw, dict) or raw.keys() not in (
                {"path", "sha256", "size"}, {"path", "sha256", "size", "missing"}):
            raise BackupError("备份清单条目格式不受支持。")
        if not isinstance(raw["path"], str) or not isinstance(raw["sha256"], str):
            raise BackupError("备份清单条目格式不受支持。")
        entry = Entry(**raw)
        if entry.path in entries or (entry.path != DATABASE and
                not entry.path.startswith(("materials/", "outputs/", "originals/knowledge/"))):
            raise BackupError("备份清单存在重复或未登记的存储根。")
        if entry.missing and not entry.path.startswith(RECONNECTABLE):
            raise BackupError("数据库或已登记产物缺失，备份损坏。")
        entries[entry.path] = entry
    if DATABASE not in entries:
        raise BackupError("备份清单中缺少数据库。")
    return data["kind"], entries


def inspect(root: Path, task_id: str | None = None):
    kind, entries = _entries(root)
    missing = []
    for entry in entries.values():
        path = _under(root, entry.path)
        if not path.exists() and not entry.missing:
            raise BackupError(f"备份缺少必须的文件：{entry.path}")
        if not path.exists() and entry.missing:
            missing.append(entry.path)
        elif _metadata(path) != (entry.sha256, entry.size):
            raise BackupError(f"备份文件校验失败：{entry.path}")
    with closing(_read_db(root / DATABASE)) as conn:
        _check_db(conn)
        _, catalog = _catalog(conn)
        recorded = {key: (entry.sha256, entry.size) for key, entry in entries.items() if key != DATABASE}
        if recorded != {entry.path: (entry.sha256, entry.size) for entry in catalog}:
            raise BackupError("文件清单与工程数据库中的登记不一致。")
        fields = _identity_fields(conn)
        if ("local_members" in fields and conn.execute(
            "SELECT 1 FROM local_members WHERE token IS NOT NULL LIMIT 1"
        ).fetchone()) or any(table in fields and conn.execute(
            f"SELECT 1 FROM {table} LIMIT 1"
        ).fetchone() for table in SESSION_TABLES):
            raise BackupError("备份含仍可用于身份验证的会话记录。")
        jobs = dict(conn.execute("SELECT status, count(*) FROM job_runs GROUP BY status"))
        task = None
        if task_id is not None:
            row = conn.execute("SELECT payload FROM creation_tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                raise BackupError("该作品不在此快照中。")
            payload = json.loads(row[0])
            task = {"id": task_id, "owner_user_id": payload.get("owner_user_id"),
                    "current_version": payload.get("current_timeline_version_id"),
                    "versions": conn.execute(
                        "SELECT id, sequence FROM timeline_versions WHERE task_id=? ORDER BY sequence", (task_id,)
                    ).fetchall(),
                    "jobs": conn.execute(
                        "SELECT id, status FROM job_runs WHERE task_id=? ORDER BY id", (task_id,)
                    ).fetchall()}
    result = {"format": FORMAT, "kind": kind, "status": "needs_sources" if missing else "verified",
              "missing_sources": missing, "job_statuses": jobs, "task": task}
    if kind == "staged_restore" and not missing:
        database = _under(root, RESTORED_DATABASE)
        if database.exists():
            _check_restored_binding(root, database, entries)
            result["restored_database"] = str(database.resolve())
        else:
            result["status"] = "needs_binding"
    return result


def _check_restored_binding(root: Path, database: Path, entries: dict[str, Entry]) -> None:
    with closing(_read_db(database)) as conn:
        _check_db(conn)
        bound_root, catalog = _catalog(conn)
        if bound_root is not None and bound_root != (root / "materials").resolve():
            raise BackupError("还原数据库未绑定到此目录中的素材。")
        if {entry.path: (entry.sha256, entry.size) for entry in catalog} != {
            path: (entry.sha256, entry.size) for path, entry in entries.items() if path != DATABASE
        }:
            raise BackupError("还原数据库中的文件登记与封存清单不一致。")


def _bind_restored_graphic_files(conn, root: Path, entries: dict[str, Entry]) -> None:
    # The snapshot records original producer facts. Only the derived database
    # may attest to a file copied and verified on this volume.
    conn.execute("DROP TABLE IF EXISTS workspace_restore_graphic_files")
    if "transform_runs" not in _tables(conn):
        return
    rows = conn.execute(
        """SELECT a.workspace_id,a.task_id,a.id,t.id,a.logical_ref,a.sha256,a.size_bytes
           FROM artifact_records a
           JOIN job_runs j ON j.id=a.producer_job_id AND j.workspace_id=a.workspace_id AND j.task_id=a.task_id
           JOIN transform_runs t ON t.job_id=j.id AND t.workspace_id=j.workspace_id AND t.task_id=j.task_id
           WHERE a.kind='graphic_source' AND j.status='succeeded' AND t.status='succeeded'
             AND t.transform_type IN ('graphic_import','media_script','native_artifact_registration')
             AND json_type(t.parameters_json,'$.file_revision')='object'
             AND EXISTS (SELECT 1 FROM json_each(j.output_refs_json) WHERE value=a.logical_ref)
             AND EXISTS (SELECT 1 FROM json_each(t.output_refs_json) WHERE value=a.logical_ref)"""
    ).fetchall()
    if not rows:
        return
    # ArtifactStore resolves its output root before joining logical references.
    # Check the restore path for links before resolving an equivalent spelling.
    output_root = _under(root, "outputs").resolve(strict=True)
    conn.execute("""CREATE TABLE workspace_restore_graphic_files (
        workspace_id TEXT NOT NULL, task_id TEXT NOT NULL, artifact_id TEXT NOT NULL,
        transform_id TEXT NOT NULL, logical_ref TEXT NOT NULL, sha256 TEXT NOT NULL,
        target_path TEXT NOT NULL, size_bytes INTEGER NOT NULL, mtime_ns INTEGER NOT NULL,
        ctime_ns INTEGER NOT NULL, device INTEGER NOT NULL, inode INTEGER NOT NULL,
        PRIMARY KEY (workspace_id, task_id, artifact_id, transform_id)
    )""")
    for workspace, task, artifact, transform, logical_ref, digest, size in rows:
        relative = f"outputs/{logical_ref}"
        entry = entries.get(relative)
        if entry is None or (entry.sha256, entry.size) != (digest, size):
            raise BackupError(f"无法核验还原图片的登记摘要与目标文件：{relative}")
        path = _under(output_root, logical_ref)
        before = graphic_file_revision(path.lstat())
        if _metadata(path) != (digest, size) or graphic_file_revision(path.lstat()) != before:
            raise BackupError(f"无法核验还原图片的登记摘要与目标文件：{relative}")
        conn.execute("INSERT INTO workspace_restore_graphic_files VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     (workspace, task, artifact, transform, logical_ref, digest, str(path), *before))


def _build_restored_database(root: Path, pending: Path, entries: dict[str, Entry]) -> None:
    material_root = (_under(root, "materials")).absolute()
    material_root.mkdir(exist_ok=True)
    sources = {
        path.removeprefix("materials/"): (entry.sha256, entry.size)
        for path, entry in entries.items() if path.startswith("materials/")
    }
    _copy(root / DATABASE, pending, entries[DATABASE])

    @contextmanager
    def write_connection():
        with closing(sqlite3.connect(pending)) as conn, conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA trusted_schema=OFF")
            mark_workspace_offline(conn)
            yield conn

    MaterialSourceFileAccess(write_connection, material_root).rebind_restored_sources(sources)
    with write_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        _bind_restored_graphic_files(conn, root, entries)
    _check_restored_binding(root, pending, entries)


def _finish_restore(root: Path):
    checked = inspect(root)
    if checked["status"] != "needs_binding":
        return checked
    _, entries = _entries(root)
    destination = root / RESTORED_DATABASE
    with tempfile.TemporaryDirectory(dir=root, prefix=".restore-binding-") as scratch:
        pending = Path(scratch) / RESTORED_DATABASE
        _build_restored_database(root, pending, entries)
        try:
            os.link(pending, destination)
        except FileExistsError:
            _check_restored_binding(root, destination, entries)
    return inspect(root)


def restore(backup: Path, destination: Path, *, allow_staged: bool = False):
    result = inspect(backup)
    kind, entries = _entries(backup)
    if kind != "backup" and not allow_staged:
        raise BackupError("请从原备份生成新的离线还原目录。")
    if destination.exists():
        restored_kind, restored_entries = _entries(destination)
        if restored_kind != "staged_restore" or restored_entries != entries:
            raise BackupError("目标目录已存在且不属于此备份。")
    else:
        _reserve(destination)
        _write_manifest(destination, list(entries.values()), kind="staged_restore")
    for entry in entries.values():
        path = _under(destination, entry.path)
        if path.exists():
            if _metadata(path) != (entry.sha256, entry.size):
                raise BackupError(f"还原目的地已有不同文件：{entry.path}")
        elif entry.path not in result["missing_sources"]:
            _copy(_under(backup, entry.path), path, entry)
    return _finish_restore(destination)


def relink(root: Path, relative: str, selected: Path):
    verified = inspect(root)
    kind, entries = _entries(root)
    entry = entries.get(relative)
    if kind != "staged_restore" or entry is None or not entry.missing:
        raise BackupError("重连只适用于离线还原中清单已标记的缺失原件。")
    if relative in verified["missing_sources"]:
        _copy(selected, _under(root, relative), entry)
    elif _metadata(selected) != (entry.sha256, entry.size):
        raise BackupError(f"文件不是备份登记的原修订：{entry.path}")
    return _finish_restore(root)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="备份和校验曜核工程。还原写入独立离线目录，不修改应用配置。")
    commands = parser.add_subparsers(dest="action", required=True)
    command = commands.add_parser("create", help="创建权限受限的离线工程备份")
    for path_arg in ("database", "materials", "outputs", "destination"):
        command.add_argument(f"--{path_arg}", required=True, type=Path)
    command = commands.add_parser("verify", help="核验文件并读取保存时的原作业状态")
    command.add_argument("root", type=Path)
    command.add_argument("--task")
    command = commands.add_parser("restore", help="复制备份到全新的离线还原目录")
    command.add_argument("backup", type=Path)
    command.add_argument("destination", type=Path)
    command = commands.add_parser("relink", help="用原修订摘要核验并补齐已登记的缺失原件")
    command.add_argument("root", type=Path)
    command.add_argument("relative")
    command.add_argument("selected", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.action == "create":
            result = create(args.database, args.materials, args.outputs, args.destination)
        elif args.action == "verify":
            result = inspect(args.root, args.task)
        elif args.action == "restore":
            result = restore(args.backup, args.destination)
        else:
            result = relink(args.root, args.relative, args.selected)
    except (OSError, sqlite3.Error, ValueError, TypeError, AttributeError, KeyError) as exc:
        print(json.dumps({"status": "failed", "detail": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["status"] == "verified" else 2


if __name__ == "__main__":
    raise SystemExit(main())
