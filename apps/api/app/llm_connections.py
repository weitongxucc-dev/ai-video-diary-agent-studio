"""The workspace's explicitly saved, optional text model connections."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from pathlib import Path

from app.assistant.provider_catalog import provider_spec
from app.config import Settings
from app.workspace_settings import (
    EXTRA_LLM_SECRET_FIELDS,
    WorkspaceSecretStoreError,
    commit_prepared_workspace_config,
    commit_prepared_workspace_secrets,
    discard_prepared_workspace_config,
    pending_credential_recovery,
    prepare_owned_workspace_config,
    prepare_workspace_secret_changes,
    read_workspace_secret,
    record_credential_recovery,
    restore_prepared_workspace_config,
    restore_prepared_workspace_secrets,
    workspace_config_path,
    workspace_config_revision,
    workspace_connection_lock,
    workspace_secret_observation,
)


class LlmConnectionSelectionError(RuntimeError):
    def __init__(self, status_code: int, code: str, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def _changed() -> LlmConnectionSelectionError:
    return LlmConnectionSelectionError(409, "llm_connection_changed", "文字服务连接已变化，请重新选择后再试。")


def _unavailable() -> LlmConnectionSelectionError:
    return LlmConnectionSelectionError(503, "llm_connection_unavailable", "暂时无法读取文字服务连接，请到设置中核对后重试。")


def _recovery_required() -> LlmConnectionSelectionError:
    return LlmConnectionSelectionError(
        409, "llm_connection_recovery_required", "上次连接保存未确认，请重新填写密钥或移除该连接。",
    )


def _model_id(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,255}", value) is not None


@dataclass(frozen=True)
class _ConnectionSlot:
    workspace_id: str
    provider: str

    @property
    def key_field(self) -> str:
        return EXTRA_LLM_SECRET_FIELDS[self.provider]

    @property
    def config_path(self) -> Path:
        return workspace_config_path(self.workspace_id).with_name(f"llm-extra-{self.provider}.json")

    @property
    def recovery_path(self) -> Path:
        return self.config_path.with_suffix(".recovery.json")

    @property
    def recovery_fields(self) -> frozenset[str]:
        return frozenset({self.key_field})

    def pending_recovery(self) -> bool:
        return bool(pending_credential_recovery(self.recovery_path, self.recovery_fields))

    def record_recovery(self, pending: bool, *, verified: bool = False) -> None:
        record_credential_recovery(
            self.recovery_path, self.config_path, self.recovery_fields if pending else frozenset(), verified=verified,
        )

    def read(self, *, observe_credential: bool = False) -> dict | None:
        try:
            revision = workspace_config_revision(self.workspace_id, self.config_path, self.recovery_path)
            if revision is None:
                raise _unavailable()
            try:
                configured_model = json.loads(self.config_path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                return None
            if configured_model == {}:  # An explicitly deleted slot.
                return None
            model = configured_model.get("model") if isinstance(configured_model, dict) else None
            if not _model_id(model):
                raise _unavailable()
        except (OSError, UnicodeError, ValueError) as exc:
            raise _unavailable() from exc
        return {
            "connection_id": self.provider,
            "provider": self.provider,
            "base_url": provider_spec(self.provider).base_url,
            "model": model,
            "revision": revision,
            "configured": workspace_secret_observation(self.workspace_id, self.key_field)
                if observe_credential and not self.pending_recovery() else None,
        }


def list_llm_connections(workspace_id: str) -> list[dict]:
    lock = workspace_connection_lock(workspace_id)
    acquired = lock.acquire(blocking=False)
    try:
        return [
            connection for provider in EXTRA_LLM_SECRET_FIELDS
            if (connection := _ConnectionSlot(workspace_id, provider).read(observe_credential=acquired)) is not None
        ]
    finally:
        if acquired:
            lock.release()


def update_llm_connection(
    workspace_id: str, provider: str, *, model: str | None, base_url: str | None,
    api_key: str | None, expected_revision: str | None, action: str,
) -> list[dict]:
    if provider not in EXTRA_LLM_SECRET_FIELDS:
        raise LlmConnectionSelectionError(422, "llm_connection_provider_unsupported", "请选择支持保存的文字服务。")
    if base_url is not None and base_url.strip().rstrip("/") != provider_spec(provider).base_url:
        raise LlmConnectionSelectionError(422, "llm_connection_address_unsupported", "请使用该文字服务的预设地址。")
    slot = _ConnectionSlot(workspace_id, provider)
    with workspace_connection_lock(workspace_id):
        current = slot.read()
        if expected_revision != (current["revision"] if current else None):
            raise _changed()
        pending = slot.pending_recovery()
        deleting = action == "delete"
        if deleting and not current and not pending:
            raise _changed()
        key = (api_key or "").strip() or None
        if pending and not deleting and key is None:
            raise _recovery_required()
        next_model = "" if deleting else (
            model.strip() if model is not None else current["model"] if current else provider_spec(provider).default_model
        )
        if not deleting and not _model_id(next_model):
            raise LlmConnectionSelectionError(422, "llm_connection_invalid_model", "请填写有效的模型名称。")
        if deleting or key is not None or not current or current["model"] != next_model:
            _save_slot(slot, next_model, key if not deleting else None, write_key=deleting or key is not None, pending=pending)
        return list_llm_connections(workspace_id)


def _save_slot(slot: _ConnectionSlot, model: str, api_key: str | None, *, write_key: bool, pending: bool) -> None:
    try:
        keys = prepare_workspace_secret_changes(slot.workspace_id, {slot.key_field: api_key}) if write_key else None
        config = prepare_owned_workspace_config(slot.config_path, ("model",), {"model": model})
        try:
            if keys is not None:
                slot.record_recovery(True)
                commit_prepared_workspace_secrets(keys)
            commit_prepared_workspace_config(config)
        except Exception as original:
            restoration_errors = []
            try:
                restore_prepared_workspace_config(config)
            except Exception as exc:
                restoration_errors.append(exc)
            if keys is not None:
                try:
                    restore_prepared_workspace_secrets(keys)
                except Exception as exc:
                    restoration_errors.append(exc)
                if not restoration_errors:
                    try:
                        slot.record_recovery(pending, verified=True)
                    except Exception as exc:
                        restoration_errors.append(exc)
            if restoration_errors:
                raise ExceptionGroup("optional connection recovery incomplete", [original, *restoration_errors])
            raise
        finally:
            discard_prepared_workspace_config(config)
        if keys is not None:
            slot.record_recovery(False, verified=True)
    except (OSError, RuntimeError, ValueError, ExceptionGroup) as exc:
        raise _unavailable() from exc


def resolve_llm_connection(workspace_id: str, selection: dict, base: Settings) -> Settings:
    """Resolve only the exact connection and model selected by the caller."""
    provider = selection.get("connection_id")
    if not isinstance(provider, str) or provider not in EXTRA_LLM_SECRET_FIELDS:
        raise _changed()
    slot = _ConnectionSlot(workspace_id, provider)
    with workspace_connection_lock(workspace_id):
        connection = slot.read()
        if (not connection or selection.get("revision") != connection["revision"]
                or selection.get("model") != connection["model"]):
            raise _changed()
        if slot.pending_recovery():
            raise _recovery_required()
        try:
            secret = read_workspace_secret(workspace_id, slot.key_field, fresh=True)
        except WorkspaceSecretStoreError as exc:
            raise _unavailable() from exc
        if not secret:
            raise LlmConnectionSelectionError(
                409, "llm_connection_key_required", "这项文字服务尚未保存密钥，请先在设置中补充。",
            )
        return replace(base, llm_provider=provider, llm_base_url=connection["base_url"], llm_model=connection["model"],
                       llm_api_key=secret, llm_api_key_provider=provider, llm_api_key_observation="present",
                       deepseek_api_key=None, deepseek_api_key_observation=None, workspace_llm_service_observation=None)
