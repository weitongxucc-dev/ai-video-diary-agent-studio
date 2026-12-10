"""Local host HTTP entry points for registered workspace backups."""

from dataclasses import asdict
from pathlib import Path
import sqlite3

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from uuid import UUID

from app.device_accounts import DeviceAccountError
from app.workspace_backup import BackupError
from app.workspace_backup_authority import export_registered_backup, verify_registered_backup
from app.workspace_restore_activation import activate_registered_restore
from app.workspace_restore_state import WorkspaceRestoreActivationRequired


class BackupDirectory(BaseModel):
    directory: str = Field(min_length=1, max_length=4096)

    def path(self) -> Path:
        path = Path(self.directory).expanduser()
        if not path.is_absolute():
            raise HTTPException(422, "请选择绝对路径下的工程备份目录。")
        return path


class ActivateBackup(BackupDirectory):
    destination: str = Field(min_length=1, max_length=4096)
    receipt_id: UUID


def build_workspace_backup_router(*, local_host, settings_for, accounts_for, credential_for=None) -> APIRouter:
    router = APIRouter(prefix="/api/workspace-backups")

    def context(request: Request):
        if not request.client or not local_host(request.client.host):
            raise HTTPException(403, "工程备份动作仅可从本地主机执行。")
        principal = getattr(request.state, "principal", None)
        settings = settings_for()
        if not settings.auth_enabled or principal is None or not principal.authenticated or not principal.workspace_id:
            raise HTTPException(403, "请先以原工作区成员登录。")
        return settings, accounts_for(), principal

    @router.post("/registered")
    def export(request: Request, body: BackupDirectory):
        settings, accounts, principal = context(request)
        try:
            backup, receipt = export_registered_backup(
                accounts, principal, database=Path(settings.database_path).expanduser().absolute(),
                materials=Path(settings.video_inbox_path), outputs=Path(settings.video_output_path),
                destination=body.path(),
            )
        except (BackupError, OSError, sqlite3.Error, DeviceAccountError) as exc:
            raise _failure(exc) from exc
        return {"backup_status": backup["status"], "provenance": asdict(receipt)}

    @router.post("/provenance")
    def verify(request: Request, body: BackupDirectory):
        _, accounts, principal = context(request)
        try:
            backup, receipt = verify_registered_backup(accounts, principal, body.path())
        except (BackupError, OSError, sqlite3.Error, DeviceAccountError) as exc:
            raise _failure(exc) from exc
        return {"backup_status": backup["status"], "provenance": asdict(receipt)}

    @router.post("/activate")
    def activate(request: Request, body: ActivateBackup):
        settings, accounts, principal = context(request)
        if credential_for is None or not settings.supabase_jwt_issuer_resolved:
            raise HTTPException(503, "当前宿主没有可用的正式接管身份。")
        destination = Path(body.destination).expanduser()
        if not destination.is_absolute():
            raise HTTPException(422, "请选择绝对路径下的还原目录。")
        try:
            return activate_registered_restore(
                accounts, principal, credential_for(), settings.supabase_jwt_issuer_resolved,
                archive=body.path(), destination=destination, receipt_id=str(body.receipt_id),
            )
        except (BackupError, OSError, sqlite3.Error, DeviceAccountError, WorkspaceRestoreActivationRequired) as exc:
            raise _failure(exc) from exc

    return router


def _failure(error: Exception) -> HTTPException:
    if isinstance(error, DeviceAccountError):
        if error.kind == "forbidden":
            return HTTPException(403, "无法核验原成员、设备或工作区授权。")
        return HTTPException(503, "工程来源登记服务暂不可用。已有副本可继续离线校验。")
    if isinstance(error, (BackupError, WorkspaceRestoreActivationRequired)):
        return HTTPException(409, str(error))
    if isinstance(error, PermissionError):
        return HTTPException(403, "没有权限执行此工程备份操作。")
    return HTTPException(409, "无法读取或写入选定的工程备份目录。")
