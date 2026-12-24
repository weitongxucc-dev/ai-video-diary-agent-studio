"""按工作区隔离的文字服务配置与密钥存储。

两块职责，都只服务当前这一个消费者——设置页写配置、对话助手和写稿读配置：

1. 工作区配置快照：非密钥字段（provider / base_url / model 等）存到每个工作区
   自己的 JSON 文件，不再共用一份全局 .env。
2. 文字服务密钥：LLM 与旧 DeepSeek 两把密钥放进系统钥匙串（macOS `security`），
   条目名按工作区分开，写入通过私有 stdin 传值。钥匙串写失败时不写入 dotenv。

旧全局 .env 里已有的明文密钥不在这单范围内：它们没有工作区归属，不自动分配、
不复制、不清除。测试使用明确指定的临时钥匙串。
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import threading
from dataclasses import dataclass, field, replace
from pathlib import Path
from tempfile import NamedTemporaryFile
from weakref import WeakValueDictionary

from app.assistant.provider_catalog import PROVIDER_CATALOG
from app.config import Settings, runtime_env_file_path

# The default connection and its recovery record select only these legacy slots.
WORKSPACE_SECRET_FIELDS = ("llm_api_key", "deepseek_api_key")
EXTRA_LLM_SECRET_FIELDS = {
    "deepseek": "extra_llm_deepseek_api_key",
    "minimax": "extra_llm_minimax_api_key",
}
# Stable extra slots are derived only from host-owned presets. Keep the two
# legacy credential field names and never accept a caller-supplied field name.
EXTRA_LLM_SECRET_FIELDS.update({
    provider: f"llm_extra_{provider}_api_key"
    for provider, spec in PROVIDER_CATALOG.items()
    if spec.auth == "api_key" and spec.base_url.startswith("https://") and provider not in EXTRA_LLM_SECRET_FIELDS
})
_STORED_SECRET_FIELDS = (*WORKSPACE_SECRET_FIELDS, *EXTRA_LLM_SECRET_FIELDS.values())

# 快照里允许出现的非密钥字段。写入前按这张名单过滤，密钥字段永远写不进去。
WORKSPACE_CONFIG_FIELDS = (
    "llm_provider", "llm_base_url", "llm_model", "deepseek_model", "llm_api_key_provider",
)

_CONFIG_ROOT_ENV = "AI_VIDEO_DIARY_WORKSPACE_CONFIG_ROOT"
_READ_ONLY_CONFIG_ROOT_ENV = "AI_VIDEO_DIARY_READ_ONLY_WORKSPACE_CONFIG_ROOT"
_KEYCHAIN_ENV = "AI_VIDEO_DIARY_KEYCHAIN_PATH"
_SERVICE_PREFIX = "ai-video-diary.workspace-secret"
_SECURITY_INPUT_BUFFER = 4096

# `security` 用 44 报「钥匙串里没这条」，这和「钥匙串锁了/拒绝访问」是两件事：
# 前者是正常的「没存过」，后者必须报出来，不能装作没有。
_ITEM_NOT_FOUND_RETURNCODE = 44
_ITEM_NOT_FOUND_TEXT = "could not be found"

_lock = threading.Lock()
_connection_locks: WeakValueDictionary[str, threading.RLock] = WeakValueDictionary()
# 键值读取缓存。删除时必须连缓存一起清掉，否则旧密钥会被缓存复活。
_secret_cache: dict[tuple[str, str], str] = {}
# Last results from authorized access in this process. Page reads never refresh them.
_secret_observations: dict[tuple[str, str], str] = {}
_read_only_observation_revisions: dict[tuple[str, str], str] = {}


def workspace_connection_lock(workspace_id: str) -> threading.RLock:
    """Return the in-process lock for this workspace's configuration and usable keys."""
    # Only registry lookup uses the cache lock. Release it before the caller
    # acquires the workspace lock or calls the credential backend.
    with _lock:
        connection_lock = _connection_locks.get(workspace_id)
        if connection_lock is None:
            connection_lock = threading.RLock()
            _connection_locks[workspace_id] = connection_lock
    return connection_lock


class WorkspaceSecretStoreError(RuntimeError):
    """系统安全存储读写失败。调用方只能报错，不许改用明文兜底。"""


class WorkspaceCredentialRecoveryRequired(WorkspaceSecretStoreError):
    code = "llm_connection_recovery_required"
    message = "上次连接保存的恢复未完成，暂时停用文字模型连接。"
    repair_action = "请重新填写并保存目标连接的密钥，或单独移除当前连接的密钥。"

    def __init__(self) -> None:
        super().__init__(f"{self.message}{self.repair_action}")


class WorkspaceDefaultConnectionIncomplete(WorkspaceSecretStoreError):
    def __init__(self) -> None:
        super().__init__("原版的默认文字服务连接不完整。请在原版中核对连接。")


class WorkspaceConnectionsReadOnly(WorkspaceSecretStoreError):
    code = "llm_connections_read_only"
    message = "试用版使用已有的文字服务连接。请在原版中更改连接。"

    def __init__(self) -> None:
        super().__init__(self.message)


def read_only_workspace_config_enabled() -> bool:
    return _READ_ONLY_CONFIG_ROOT_ENV in os.environ


def require_workspace_connections_writable() -> None:
    if read_only_workspace_config_enabled():
        raise WorkspaceConnectionsReadOnly()


def require_read_only_local_workspace(workspace_id: str, base: Settings | None = None) -> None:
    if read_only_workspace_config_enabled() and (
        workspace_id != "local" or os.getenv("SUPABASE_URL") or os.getenv("SUPABASE_PUBLISHABLE_KEY")
        or (base is not None and (base.supabase_url or base.supabase_publishable_key))
    ):
        raise WorkspaceSecretStoreError("试用连接仅能在本机工作区使用。")


def workspace_config_root() -> Path:
    """工作区配置根目录。没显式配置时贴在 dotenv 旁边，不进仓库。"""
    if read_only_workspace_config_enabled():
        root = Path(os.environ[_READ_ONLY_CONFIG_ROOT_ENV]).expanduser()
        if not root.is_absolute() or not root.is_dir():
            raise WorkspaceSecretStoreError("暂时无法读取原版的连接配置。请在原版中核对连接。")
        return root
    override = os.getenv(_CONFIG_ROOT_ENV)
    if override:
        return Path(override).expanduser()
    return runtime_env_file_path().parent / "workspaces"


def workspace_config_path(workspace_id: str) -> Path:
    require_read_only_local_workspace(workspace_id)
    directory = workspace_config_root() / _safe_segment(workspace_id)
    if read_only_workspace_config_enabled() and (directory.is_symlink() or not directory.is_dir()):
        raise WorkspaceSecretStoreError("暂时无法读取原版的连接配置。请在原版中核对连接。")
    return directory / "config.json"


def extra_workspace_connection_path(workspace_id: str, provider: str) -> Path:
    return workspace_config_path(workspace_id).with_name(f"llm-extra-{provider}.json")


def _safe_segment(workspace_id: str) -> str:
    """工作区 id 进文件路径前必须只剩安全字符。"""
    cleaned = "".join(char if char.isalnum() or char in "-_" else "-" for char in workspace_id)
    return cleaned or "unknown"


def _service_name(workspace_id: str, field: str) -> str:
    return f"{_SERVICE_PREFIX}.{_safe_segment(workspace_id)}.{field}"


def _keychain_args() -> list[str]:
    """指定临时钥匙串时用它，测试因此完全不碰登录钥匙串。

    `security` 的钥匙串是位置参数，不是 `-k`。
    """
    keychain = os.getenv(_KEYCHAIN_ENV)
    if read_only_workspace_config_enabled() and (
        not keychain or not Path(keychain).is_absolute() or not Path(keychain).is_file()
    ):
        raise WorkspaceSecretStoreError("暂时无法读取原版保存的密钥。请在原版中核对连接。")
    return [keychain] if keychain else []


def _run_security(arguments: list[str], *, command_input: str | None = None) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["/usr/bin/security", *arguments],
            input=command_input, text=True, capture_output=True, check=False,
            encoding="utf-8" if command_input is not None else None,
            errors="replace" if command_input is not None else None,
        )
    except OSError as exc:  # security 不存在说明不是 macOS 桌面环境
        raise WorkspaceSecretStoreError("系统钥匙串不可用，密钥没有保存。") from exc


def _is_item_not_found(result: subprocess.CompletedProcess[str]) -> bool:
    return _ITEM_NOT_FOUND_TEXT in (result.stderr or "")


def _require_store(result: subprocess.CompletedProcess[str], action: str) -> None:
    """除「没有这条」以外的失败都是真实的安全边界问题，必须让调用方看见。"""
    if result.returncode == 0 or _is_item_not_found(result):
        return
    raise WorkspaceSecretStoreError(f"密钥{action}失败：系统钥匙串拒绝了这次操作。")


def _require_write(result: subprocess.CompletedProcess[str], action: str) -> None:
    """An interactive command can diagnose failure even when the process exits zero."""
    if result.returncode == 0 and not result.stdout and not result.stderr:
        return
    raise WorkspaceSecretStoreError(f"密钥{action}失败：系统钥匙串拒绝了这次写入。")


def _security_input_line(arguments: list[str]) -> str:
    # security -i parses a single line with its own quotes and backslash
    # escapes. Never let a field terminate the command or overflow its buffer.
    if any(any(char in argument for char in "\r\n\0") for argument in arguments):
        raise WorkspaceSecretStoreError("钥匙串写入参数包含换行或空字符，密钥没有保存。")
    quoted = ['"' + argument.replace("\\", "\\\\").replace('"', '\\"') + '"' for argument in arguments]
    line = " ".join(quoted) + "\n"
    try:
        size = len(line.encode("utf-8"))
    except UnicodeEncodeError:
        raise WorkspaceSecretStoreError("钥匙串写入参数编码无效，密钥没有保存。") from None
    if size >= _SECURITY_INPUT_BUFFER:
        raise WorkspaceSecretStoreError("钥匙串写入参数超过系统长度限制，密钥没有保存。")
    return line


def _secret_write_line(workspace_id: str, field: str, value: str) -> str:
    if not value.strip():
        raise WorkspaceSecretStoreError("密钥内容为空，没有保存。")
    return _security_input_line([
        "add-generic-password",
        "-a", workspace_id,
        "-s", _service_name(workspace_id, field),
        "-w", value,
        "-U",
        *_keychain_args(),
    ])


def save_workspace_secret(workspace_id: str, field: str, value: str) -> None:
    """把一把密钥写进系统钥匙串。失败即抛错，调用方不得退回明文。"""
    if field not in _STORED_SECRET_FIELDS:
        raise ValueError(f"不是本单范围内的文字服务密钥：{field}")
    require_workspace_connections_writable()
    command = _secret_write_line(workspace_id, field, value)
    result = _run_security(["-i"], command_input=command)
    _require_write(result, "保存")
    with _lock:
        _secret_cache.pop((workspace_id, field), None)
        _secret_observations[(workspace_id, field)] = "present"


def read_workspace_secret(workspace_id: str, field: str, *, fresh: bool = False) -> str | None:
    if field not in _STORED_SECRET_FIELDS:
        raise ValueError(f"不是本单范围内的文字服务密钥：{field}")
    read_only = read_only_workspace_config_enabled()
    if not fresh and not read_only:
        with _lock:
            cached = _secret_cache.get((workspace_id, field))
        if cached is not None:
            return cached
    value = read_workspace_secret_fresh(workspace_id, field)
    with _lock:
        if value:
            _secret_cache[(workspace_id, field)] = value
        elif read_only:
            _secret_cache.pop((workspace_id, field), None)
    return value


def _read_only_credential_revision(workspace_id: str, field: str) -> str:
    if field in WORKSPACE_SECRET_FIELDS:
        config = workspace_config_path(workspace_id)
        recovery = _credential_recovery_path(workspace_id)
        fields = frozenset(WORKSPACE_SECRET_FIELDS)
    else:
        provider = next(provider for provider, name in EXTRA_LLM_SECRET_FIELDS.items() if name == field)
        config = extra_workspace_connection_path(workspace_id, provider)
        recovery = config.with_suffix(".recovery.json")
        fields = frozenset({field})
    revision = workspace_config_revision(workspace_id, config, recovery)
    if revision is None:
        raise WorkspaceSecretStoreError("暂时无法核对原版的连接配置。请稍后再试。")
    if pending_credential_recovery(recovery, fields):
        raise WorkspaceCredentialRecoveryRequired()
    if field in WORKSPACE_SECRET_FIELDS:
        load_workspace_config(workspace_id)
    elif not config.is_file():
        raise WorkspaceSecretStoreError("暂时无法核对原版的连接配置。请稍后再试。")
    if workspace_config_revision(workspace_id, config, recovery) != revision:
        raise WorkspaceSecretStoreError("原版的连接已变化。请重新核对后再试。")
    return revision


def read_workspace_secret_fresh(workspace_id: str, field: str, *, recoverable: bool = False) -> str | None:
    """Read the owned backend without using or populating the cache."""
    if field not in _STORED_SECRET_FIELDS:
        raise ValueError(f"不是本单范围内的文字服务密钥：{field}")
    revision = _read_only_credential_revision(workspace_id, field) if read_only_workspace_config_enabled() else None
    identity = (workspace_id, field)
    try:
        result = _run_security([
            "find-generic-password",
            "-a", workspace_id,
            "-s", _service_name(workspace_id, field),
            "-w",
            *_keychain_args(),
        ])
        _require_store(result, "读取")
        value = None if _is_item_not_found(result) else result.stdout.strip("\n")
        if recoverable and value is not None and (not value.strip() or result.stdout not in (value, value + "\n")):
            raise WorkspaceSecretStoreError("无法确认可恢复的原密钥，配置未保存。")
        if revision is not None and revision != _read_only_credential_revision(workspace_id, field):
            raise WorkspaceSecretStoreError("原版的连接已变化。请重新核对后再试。")
    except WorkspaceSecretStoreError:
        with _lock:
            _read_only_observation_revisions.pop(identity, None)
            _secret_observations[identity] = "unavailable"
        raise
    with _lock:
        if revision is not None:
            _read_only_observation_revisions[identity] = revision
        else:
            _read_only_observation_revisions.pop(identity, None)
        _secret_observations[identity] = "present" if value else "missing"
    return value


def _secret_observation(workspace_id: str, field: str, revision: str | None) -> str:
    """Call under the cache lock. Shared settings reuse only matching observations."""
    identity = (workspace_id, field)
    if read_only_workspace_config_enabled() and (
        revision is None or _read_only_observation_revisions.get(identity) != revision
    ):
        return "unknown"
    return _secret_observations.get(identity, "unknown")


def workspace_secret_observation(workspace_id: str, field: str, revision: str | None = None) -> bool | None:
    """Return process-local knowledge without resolving a credential."""
    with _lock:
        status = _secret_observation(workspace_id, field, revision)
    return {"present": True, "missing": False}.get(status)


def delete_workspace_secret(workspace_id: str, field: str) -> bool:
    """删除一把密钥。返回是否真的删掉了一条；缓存同时清掉。

    钥匙串拒绝或锁定时抛错，不当成「没删掉」——那会让界面显示已删、实际还在。
    """
    if field not in _STORED_SECRET_FIELDS:
        raise ValueError(f"不是本单范围内的文字服务密钥：{field}")
    require_workspace_connections_writable()
    result = _run_security([
        "delete-generic-password",
        "-a", workspace_id,
        "-s", _service_name(workspace_id, field),
        *_keychain_args(),
    ])
    with _lock:
        _secret_cache.pop((workspace_id, field), None)
    _require_store(result, "删除")
    with _lock:
        _secret_observations[(workspace_id, field)] = "missing"
    return not _is_item_not_found(result)


def _workspace_config_fields(
    payload: object, allowed_fields: tuple[str, ...] = WORKSPACE_CONFIG_FIELDS,
) -> dict[str, str]:
    if not isinstance(payload, dict):
        return {}
    return {
        key: value
        for key, value in payload.items()
        if key in allowed_fields and isinstance(value, str) and value
    }


def load_workspace_config(workspace_id: str) -> dict[str, str]:
    """读工作区配置快照。文件不存在就是空配置，不是错误。"""
    path = workspace_config_path(workspace_id)
    if not read_only_workspace_config_enabled():
        if not path.exists():
            return {}
        return _workspace_config_fields(json.loads(path.read_text(encoding="utf-8")))
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise WorkspaceDefaultConnectionIncomplete()
        config = _workspace_config_fields(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        raise WorkspaceDefaultConnectionIncomplete() from exc
    if not all(config.get(field, "").strip() for field in ("llm_provider", "llm_base_url", "llm_model")):
        raise WorkspaceDefaultConnectionIncomplete()
    return config


@dataclass
class PreparedWorkspaceConfig:
    path: Path
    original: tuple | None = field(repr=False)
    temporary: Path
    staged: tuple = field(repr=False)
    merged: dict[str, str]
    attempted: bool = False


def _workspace_config_file_state(path: Path) -> tuple | None:
    try:
        before = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(before.st_mode):
        raise RuntimeError("workspace config target is not a regular file")
    payload = path.read_bytes()
    after = path.lstat()
    def identity(value):
        return (value.st_dev, value.st_ino, stat.S_IMODE(value.st_mode), value.st_mtime_ns, value.st_size)
    if identity(before) != identity(after):
        raise RuntimeError("workspace config changed while reading")
    return (*identity(after), payload)


def _credential_recovery_path(workspace_id: str) -> Path:
    return workspace_config_path(workspace_id).with_name("llm-credential-recovery.json")


def pending_workspace_credential_recovery(workspace_id: str) -> frozenset[str]:
    """Return the credential slots covered by the durable write-ahead record."""
    return pending_credential_recovery(_credential_recovery_path(workspace_id), frozenset(WORKSPACE_SECRET_FIELDS))


def pending_credential_recovery(path: Path, slots: frozenset[str]) -> frozenset[str]:
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            return slots
        fields = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return frozenset()
    except (OSError, UnicodeError, ValueError):
        return slots
    if (isinstance(fields, list) and fields
            and all(isinstance(field, str) and field in slots for field in fields)):
        return frozenset(fields)
    return slots


def _sync_workspace_directory(path: Path) -> None:
    if os.name == "nt":
        return
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def record_workspace_credential_recovery(workspace_id: str, fields: frozenset[str], *, verified: bool = False) -> None:
    """Durably fence the affected slots, or release them after verified persistence."""
    record_credential_recovery(_credential_recovery_path(workspace_id), workspace_config_path(workspace_id), fields,
                               verified=verified)


def record_credential_recovery(path: Path, config_path: Path, fields: frozenset[str], *, verified: bool = False) -> None:
    require_workspace_connections_writable()
    if verified:
        try:
            with config_path.open("rb") as config:
                os.fsync(config.fileno())
        except FileNotFoundError:
            pass
        _sync_workspace_directory(path.parent)
    if not fields:
        path.unlink(missing_ok=True)
    else:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temporary, staged = _stage_workspace_config(path, json.dumps(sorted(fields)).encode("utf-8"))
        try:
            with temporary.open("rb") as marker:
                os.fsync(marker.fileno())
            os.replace(temporary, path)
        finally:
            if _workspace_config_file_state(temporary) == staged:
                temporary.unlink()
    _sync_workspace_directory(path.parent)
    if fields:
        _sync_workspace_directory(path.parent.parent)


def observe_workspace_connection(workspace_id: str, observe) -> tuple[Settings, str | None]:
    """Pair the observation with its generation without waiting for credential access."""
    lock = workspace_connection_lock(workspace_id)
    if not lock.acquire(blocking=False):
        return observe(workspace_id), None
    try:
        revision = workspace_connection_revision(workspace_id)
        observed = observe(workspace_id)
        return observed, revision if revision == workspace_connection_revision(workspace_id) else None
    finally:
        lock.release()


def workspace_connection_revision(workspace_id: str) -> str | None:
    """Identify the workspace config generation using filesystem metadata only."""
    return workspace_config_revision(
        workspace_id, workspace_config_path(workspace_id), _credential_recovery_path(workspace_id),
    )


def workspace_config_revision(workspace_id: str, *paths: Path) -> str | None:
    identities = []
    if read_only_workspace_config_enabled():
        # The original app can create and remove a recovery marker without
        # leaving a changed file behind. Include the workspace directory epoch.
        directory = workspace_config_path(workspace_id).parent.lstat()
        if not stat.S_ISDIR(directory.st_mode):
            return None
        identities.append((directory.st_dev, directory.st_ino, directory.st_mtime_ns, directory.st_ctime_ns))
    for path in paths:
        try:
            info = path.lstat()
        except FileNotFoundError:
            identities.append(None)
            continue
        if not stat.S_ISREG(info.st_mode):
            return None
        identities.append((info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size))
    payload = json.dumps([workspace_id, identities], separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _stage_workspace_config(path: Path, payload: bytes, mode: int = 0o600) -> tuple[Path, tuple]:
    temporary_path = None
    identity = None
    try:
        with NamedTemporaryFile("wb", dir=path.parent, prefix=f"{path.name}.", suffix=".tmp", delete=False) as stream:
            temporary_path = Path(stream.name)
            created = os.fstat(stream.fileno())
            identity = (created.st_dev, created.st_ino)
            stream.write(payload)
        temporary_path.chmod(mode)
        return temporary_path, _workspace_config_file_state(temporary_path)
    except Exception as original:
        if temporary_path is not None:
            try:
                current = temporary_path.lstat()
                if (current.st_dev, current.st_ino) != identity:
                    raise RuntimeError("workspace temporary ownership changed; cleanup refused")
                temporary_path.unlink()
            except FileNotFoundError:
                pass
            except Exception as cleanup:
                raise ExceptionGroup("workspace staging and cleanup failed", [original, cleanup]) from original
        raise


def prepare_workspace_config(workspace_id: str, fields: dict[str, str]) -> PreparedWorkspaceConfig:
    """Prepare the existing filtered merge, retaining the exact owned original."""

    return prepare_owned_workspace_config(workspace_config_path(workspace_id), WORKSPACE_CONFIG_FIELDS, fields)


def prepare_owned_workspace_config(path: Path, allowed_fields: tuple[str, ...], fields: dict[str, str]) -> PreparedWorkspaceConfig:
    require_workspace_connections_writable()
    rejected = sorted(key for key in fields if key in _STORED_SECRET_FIELDS)
    if rejected:
        raise WorkspaceSecretStoreError(
            f"密钥不能写进配置文件：{', '.join(rejected)}"
        )
    original = _workspace_config_file_state(path)
    merged = _workspace_config_fields(json.loads(original[-1].decode("utf-8")), allowed_fields) if original is not None else {}
    for key, value in fields.items():
        if key in allowed_fields and isinstance(value, str):
            cleaned = value.strip()
            if cleaned:
                merged[key] = cleaned
            else:
                merged.pop(key, None)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary, staged = _stage_workspace_config(path, json.dumps(merged, ensure_ascii=False, indent=2).encode("utf-8"))
    return PreparedWorkspaceConfig(path, original, temporary, staged, merged)


def commit_prepared_workspace_config(prepared: PreparedWorkspaceConfig) -> None:
    require_workspace_connections_writable()
    if _workspace_config_file_state(prepared.path) != prepared.original:
        raise RuntimeError("workspace config changed before save")
    prepared.attempted = True
    os.replace(prepared.temporary, prepared.path)
    if _workspace_config_file_state(prepared.path) != prepared.staged:
        raise RuntimeError("workspace config replacement could not be confirmed")


def restore_prepared_workspace_config(prepared: PreparedWorkspaceConfig) -> None:
    require_workspace_connections_writable()
    if not prepared.attempted:
        return
    current = _workspace_config_file_state(prepared.path)
    if current == prepared.original:
        return
    if current != prepared.staged:
        raise RuntimeError("workspace config changed outside this save; restoration refused")
    if prepared.original is None:
        prepared.path.unlink()
        if _workspace_config_file_state(prepared.path) is not None:
            raise RuntimeError("workspace config removal could not be confirmed")
        return
    temporary, staged = _stage_workspace_config(prepared.path, prepared.original[-1], prepared.original[2])
    try:
        if _workspace_config_file_state(prepared.path) != current:
            raise RuntimeError("workspace config changed before restoration")
        os.replace(temporary, prepared.path)
        if _workspace_config_file_state(prepared.path) != staged:
            raise RuntimeError("workspace config restoration could not be confirmed")
    except Exception as original:
        try:
            if _workspace_config_file_state(temporary) == staged:
                temporary.unlink()
        except Exception as cleanup:
            raise ExceptionGroup("workspace restoration and cleanup failed", [original, cleanup]) from original
        raise


def discard_prepared_workspace_config(prepared: PreparedWorkspaceConfig) -> None:
    require_workspace_connections_writable()
    current = _workspace_config_file_state(prepared.temporary)
    if current is not None:
        if current != prepared.staged:
            raise RuntimeError("workspace temporary file changed; cleanup refused")
        prepared.temporary.unlink()


def save_workspace_config(workspace_id: str, fields: dict[str, str]) -> dict[str, str]:
    """Save the single owned config merge; secrets never enter this plan."""
    prepared = prepare_workspace_config(workspace_id, fields)
    try:
        commit_prepared_workspace_config(prepared)
    except Exception as original:
        try:
            discard_prepared_workspace_config(prepared)
        except Exception as cleanup:
            raise ExceptionGroup("workspace write and cleanup failed", [original, cleanup]) from original
        raise
    discard_prepared_workspace_config(prepared)
    return prepared.merged


@dataclass
class PreparedWorkspaceSecrets:
    workspace_id: str
    originals: dict[str, str | None] = field(repr=False)
    cache_before: dict[str, str | None] = field(repr=False)
    updates: dict[str, str | None] = field(repr=False)
    attempted: list[str] = field(default_factory=list)
    confirmed: set[str] = field(default_factory=set)


def prepare_workspace_secret_changes(workspace_id: str, updates: dict[str, str | None]) -> PreparedWorkspaceSecrets:
    require_workspace_connections_writable()
    for name, value in updates.items():
        if name not in _STORED_SECRET_FIELDS:
            raise ValueError(f"不是本单范围内的文字服务密钥：{name}")
        if value is not None:
            _secret_write_line(workspace_id, name, value)
    with _lock:
        cached = {name: _secret_cache.get((workspace_id, name)) for name in updates}
    originals = {name: read_workspace_secret_fresh(workspace_id, name, recoverable=True) for name in updates}
    for name, original in originals.items():
        if original is not None:
            try:
                _secret_write_line(workspace_id, name, original)
            except WorkspaceSecretStoreError as exc:
                raise WorkspaceSecretStoreError("无法确认可恢复的原密钥，配置未保存。") from exc
    return PreparedWorkspaceSecrets(workspace_id, originals, cached, dict(updates))


def commit_prepared_workspace_secrets(prepared: PreparedWorkspaceSecrets) -> None:
    require_workspace_connections_writable()
    for name, value in prepared.updates.items():
        if read_workspace_secret_fresh(prepared.workspace_id, name) != prepared.originals[name]:
            raise WorkspaceSecretStoreError("密钥在保存前已变化，配置未保存。")
        prepared.attempted.append(name)
        if value is None:
            if delete_workspace_secret(prepared.workspace_id, name):
                prepared.confirmed.add(name)
        else:
            save_workspace_secret(prepared.workspace_id, name, value)
            prepared.confirmed.add(name)
        if read_workspace_secret_fresh(prepared.workspace_id, name) != value:
            raise WorkspaceSecretStoreError("无法确认密钥保存结果。")


def restore_prepared_workspace_secrets(prepared: PreparedWorkspaceSecrets) -> None:
    require_workspace_connections_writable()
    failures = []
    for name in reversed(prepared.attempted):
        previous = prepared.originals[name]
        try:
            current = read_workspace_secret_fresh(prepared.workspace_id, name)
            if current != previous:
                if name not in prepared.confirmed or current != prepared.updates[name]:
                    raise WorkspaceSecretStoreError("密钥改变不属于已确认的本次写入，恢复被拒绝。")
                if previous is None:
                    delete_workspace_secret(prepared.workspace_id, name)
                else:
                    save_workspace_secret(prepared.workspace_id, name, previous)
                if read_workspace_secret_fresh(prepared.workspace_id, name) != previous:
                    raise WorkspaceSecretStoreError("无法确认密钥恢复结果。")
            with _lock:
                cached = prepared.cache_before[name]
                if cached is None:
                    _secret_cache.pop((prepared.workspace_id, name), None)
                else:
                    _secret_cache[(prepared.workspace_id, name)] = cached
        except Exception as exc:
            with _lock:
                _secret_cache.pop((prepared.workspace_id, name), None)
                _secret_observations[(prepared.workspace_id, name)] = "unavailable"
            failures.append(exc)
    if failures:
        raise ExceptionGroup("workspace secret restoration incomplete", failures)


@dataclass(frozen=True)
class WorkspaceSettings:
    """一个工作区当前生效的文字服务配置。"""

    workspace_id: str
    settings: Settings

    @property
    def has_workspace_secret(self) -> bool:
        return bool(self.settings.effective_llm_api_key)


def workspace_settings(
    workspace_id: str,
    base: Settings | None = None,
) -> WorkspaceSettings:
    """产品默认打底，叠本工作区快照与本工作区钥匙串里的密钥。

    另一工作区存了什么，这里看不到；也不读别的 id 的配置。全局 dotenv 里的旧文字
    配置和明文密钥不叠进来——它们没有工作区归属，叠进来就等于把一把没有归属的
    旧密钥分给了这个工作区。
    """
    require_read_only_local_workspace(workspace_id, base)
    read_only = read_only_workspace_config_enabled()
    with workspace_connection_lock(workspace_id):
        revision = workspace_connection_revision(workspace_id) if read_only else None
        if read_only and revision is None:
            raise WorkspaceSecretStoreError("暂时无法核对原版的连接配置。请稍后再试。")
        if pending_workspace_credential_recovery(workspace_id):
            raise WorkspaceCredentialRecoveryRequired()
        settings = _workspace_connection_settings(workspace_id, base)
        secrets = {
            field: value for field in WORKSPACE_SECRET_FIELDS
            if (value := read_workspace_secret(workspace_id, field))
        }
        if read_only and workspace_connection_revision(workspace_id) != revision:
            raise WorkspaceSecretStoreError("原版的连接已变化。请重新核对后再试。")
    return WorkspaceSettings(workspace_id=workspace_id,
                             settings=replace(settings, llm_connection_origin="default", **secrets))


def _workspace_connection_settings(
    workspace_id: str, base: Settings | None, *, observe: bool = False,
) -> Settings:
    defaults = replace(
        base or Settings.from_env(),
        llm_provider=None,
        llm_api_key=None,
        llm_api_key_observation=None,
        workspace_llm_service_observation=None,
        llm_api_key_provider=None,
        llm_base_url=None,
        llm_model=None,
        deepseek_api_key=None,
        deepseek_api_key_observation=None,
        deepseek_model=Settings.deepseek_model,
    )
    try:
        config = load_workspace_config(workspace_id)
    except WorkspaceDefaultConnectionIncomplete:
        if not observe:
            raise
        return replace(defaults, llm_api_key_observation="unavailable", deepseek_api_key_observation="unavailable")
    return replace(defaults, **config)


def observed_workspace_settings(workspace_id: str, base: Settings | None = None) -> Settings:
    """Project the current config and existing credential observations without a Keychain read."""
    require_read_only_local_workspace(workspace_id, base)
    read_only = read_only_workspace_config_enabled()
    revision = workspace_connection_revision(workspace_id) if read_only else None
    if read_only and revision is None:
        raise WorkspaceSecretStoreError("暂时无法核对原版的连接配置。请稍后再试。")
    connection_lock = workspace_connection_lock(workspace_id)
    if not connection_lock.acquire(blocking=False):
        # An observation must not wait for the credential backend, or reuse the
        # cached verification while the configuration and keys may be changing.
        return replace(_workspace_connection_settings(workspace_id, base, observe=True),
                       llm_api_key_observation="unknown", deepseek_api_key_observation="unknown")
    try:
        settings = _workspace_connection_settings(workspace_id, base, observe=True)
        if pending_workspace_credential_recovery(workspace_id):
            recovery = WorkspaceCredentialRecoveryRequired
            return replace(settings, llm_api_key_observation="unavailable", deepseek_api_key_observation="unavailable",
                workspace_llm_service_observation=(workspace_id, {
                    "state": "unavailable", "label": "连接待恢复", "fields_filled": False, "verified": False,
                    "cause": recovery.code, "detail": recovery.message, "repair_action": recovery.repair_action,
                    "observed_at": "",
                }))
        if read_only and workspace_connection_revision(workspace_id) != revision:
            raise WorkspaceSecretStoreError("原版的连接已变化。请重新核对后再试。")
        if read_only and settings.llm_provider is None:
            return settings
        with _lock:
            observations = {field: _secret_observation(workspace_id, field, revision)
                            for field in WORKSPACE_SECRET_FIELDS}
            # A prior model result is only reusable with the same known credential.
            cached = {field: _secret_cache.get((workspace_id, field)) for field, state in observations.items()
                      if state == "present"}
    finally:
        connection_lock.release()
    observed = replace(settings, **{f"{field}_observation": state for field, state in observations.items()})
    service = replace(observed, **cached).llm_service_status(workspace_id)
    return replace(observed, workspace_llm_service_observation=(workspace_id, service))


def cached_workspace_secrets(workspace_id: str) -> tuple[str, ...]:
    """Known values for redaction only. Never resolve a credential from storage here."""
    with _lock:
        return tuple(value for field in _STORED_SECRET_FIELDS if (value := _secret_cache.get((workspace_id, field))))


def workspace_pi_config_dir(workspace_id: str, parent: Path) -> Path:
    """Pi 运行配置与会话按工作区分开，不共用一个 agent 根目录。"""
    root = parent / "workspaces" / _safe_segment(workspace_id)
    (root / "sessions").mkdir(mode=0o700, parents=True, exist_ok=True)
    root.chmod(0o700)
    return root
