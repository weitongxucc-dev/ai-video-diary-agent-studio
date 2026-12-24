"""The workspace's explicitly saved, optional text model connections."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from pathlib import Path
from time import monotonic
from typing import Callable, TypeGuard

import httpx

from app.assistant.pi_model_catalog import model_catalog, model_metadata
from app.assistant.provider_catalog import allows_anonymous_local, provider_spec
from app.assistant.runtime_configuration import requires_model_api_key
from app.config import Settings
from app.workspace_settings import (
    EXTRA_LLM_SECRET_FIELDS,
    WorkspaceCredentialRecoveryRequired,
    WorkspaceSecretStoreError,
    commit_prepared_workspace_config,
    commit_prepared_workspace_secrets,
    discard_prepared_workspace_config,
    observed_workspace_settings,
    pending_credential_recovery,
    pending_workspace_credential_recovery,
    prepare_owned_workspace_config,
    prepare_workspace_secret_changes,
    read_workspace_secret,
    record_credential_recovery,
    restore_prepared_workspace_config,
    restore_prepared_workspace_secrets,
    extra_workspace_connection_path,
    read_only_workspace_config_enabled,
    require_read_only_local_workspace,
    require_workspace_connections_writable,
    workspace_config_revision,
    workspace_connection_lock,
    workspace_connection_revision,
    workspace_secret_observation,
    workspace_settings,
)


# These are documented OpenAI-compatible, read-only endpoints for the preset origins.
_MODEL_DIRECTORY_URLS = {
    "deepseek": "https://api.deepseek.com/models",
    "minimax": "https://api.minimax.cn/v1/models",
}
_MAX_MODEL_DIRECTORY_BYTES = 256 * 1024
_MODEL_DIRECTORY_TIMEOUT_SECONDS = 8
_MODEL_LIMIT = 32
_LEGACY_CONNECTIONS = frozenset({"deepseek", "minimax"})
_LOCAL_CONNECTIONS = frozenset({"ollama", "lmstudio"})
EXTRA_LLM_CONNECTIONS = frozenset(EXTRA_LLM_SECRET_FIELDS) | _LOCAL_CONNECTIONS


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


def _model_id(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,255}", value) is not None


@dataclass(frozen=True)
class _ConnectionSlot:
    workspace_id: str
    provider: str

    @property
    def key_field(self) -> str | None:
        return EXTRA_LLM_SECRET_FIELDS.get(self.provider)

    @property
    def config_path(self) -> Path:
        return extra_workspace_connection_path(self.workspace_id, self.provider)

    @property
    def recovery_path(self) -> Path:
        return self.config_path.with_suffix(".recovery.json")

    @property
    def recovery_fields(self) -> frozenset[str]:
        return frozenset({self.key_field}) if self.key_field else frozenset()

    def pending_recovery(self) -> bool:
        return bool(self.recovery_fields and pending_credential_recovery(self.recovery_path, self.recovery_fields))

    def record_recovery(self, pending: bool, *, verified: bool = False) -> None:
        record_credential_recovery(
            self.recovery_path, self.config_path, self.recovery_fields if pending else frozenset(), verified=verified,
        )

    def read(self, *, observe_credential: bool = False) -> dict | None:
        config_path, recovery_path = self.config_path, self.recovery_path
        try:
            revision = workspace_config_revision(self.workspace_id, config_path, recovery_path)
            if revision is None:
                raise _unavailable()
            try:
                configured_model = json.loads(config_path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                configured_model = {}
            # The list route can read while a save holds the workspace lock.
            # A model must be returned with the revision of that same snapshot.
            if revision != workspace_config_revision(self.workspace_id, config_path, recovery_path):
                raise _unavailable()
            if configured_model == {}:
                return None
            if not isinstance(configured_model, dict):
                raise _unavailable()
            model = configured_model.get("model")
            additional = json.loads(configured_model.get("additional_models", "[]"))
            if (not _model_id(model) or not isinstance(additional, list) or len(additional) > _MODEL_LIMIT
                    or not all(_model_id(item) for item in additional) or model in additional
                    or len(additional) != len(set(additional))):
                raise _unavailable()
        except (OSError, UnicodeError, ValueError, TypeError) as exc:
            raise _unavailable() from exc
        origin = provider_spec(self.provider).base_url
        return {
            "connection_id": self.provider,
            "provider": self.provider,
            "base_url": origin,
            "model": model,
            "revision": revision,
            "additional_models": additional,
            "configured": (workspace_secret_observation(self.workspace_id, self.key_field, revision)
                           if observe_credential and not self.pending_recovery() else None)
                          if self.key_field else allows_anonymous_local(self.provider, origin),
        }


def list_llm_connections(workspace_id: str) -> list[dict]:
    lock = workspace_connection_lock(workspace_id)
    acquired = lock.acquire(blocking=False)
    try:
        connections = [
            connection for provider in (*EXTRA_LLM_SECRET_FIELDS, *sorted(_LOCAL_CONNECTIONS))
            if (connection := _ConnectionSlot(workspace_id, provider).read(observe_credential=acquired)) is not None
        ]
    finally:
        if acquired:
            lock.release()
    if not connections:
        return connections
    snapshot = model_catalog()
    for connection in connections:
        additional = connection.pop("additional_models")
        provider, endpoint = connection["provider"], connection["base_url"]
        models = [model_metadata(provider, endpoint, model, snapshot=snapshot) for model in (connection["model"], *additional)]
        connection.update(models=models, thinking_levels=models[0]["thinking_levels"],
                          directory_available=_MODEL_DIRECTORY_URLS.get(provider) == f"{endpoint}/models")
    return connections


def update_llm_connection(
    workspace_id: str, provider: str, *, model: str | None, base_url: str | None,
    api_key: str | None, expected_revision: str | None, action: str, additional_models: list[str] | None = None,
) -> list[dict]:
    require_workspace_connections_writable()
    if provider not in EXTRA_LLM_CONNECTIONS:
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
        if key is not None and not slot.key_field:
            raise LlmConnectionSelectionError(422, "llm_connection_key_unsupported", "这项本机连接不使用密钥。")
        if pending and not deleting and key is None:
            raise _recovery_required()
        next_model = ""
        if not deleting:
            if model is not None:
                next_model = model.strip()
            elif current:
                next_model = current["model"]
            elif provider in _LEGACY_CONNECTIONS:
                next_model = provider_spec(provider).default_model
        if not deleting and not _model_id(next_model):
            raise LlmConnectionSelectionError(422, "llm_connection_invalid_model", "请填写有效的模型名称。")
        previous = current["additional_models"] if current else []
        if additional_models is not None and (len(additional_models) > _MODEL_LIMIT or not all(_model_id(item) for item in additional_models)):
            raise LlmConnectionSelectionError(422, "llm_connection_invalid_model", "请核对要保存的模型名称。")
        candidates = previous if additional_models is None else additional_models
        extra = list(dict.fromkeys(item for item in candidates if item != next_model)) if not deleting else []
        if deleting or key is not None or not current or current["model"] != next_model or previous != extra:
            _save_slot(slot, next_model, extra, key if not deleting else None, write_key=deleting or key is not None, pending=pending)
    return list_llm_connections(workspace_id)


def _save_slot(slot: _ConnectionSlot, model: str, additional_models: list[str], api_key: str | None, *, write_key: bool, pending: bool) -> None:
    try:
        key_field = slot.key_field
        keys = prepare_workspace_secret_changes(slot.workspace_id, {key_field: api_key}) if write_key and key_field else None
        config = prepare_owned_workspace_config(slot.config_path, ("model", "additional_models"), {
            "model": model, "additional_models": json.dumps(additional_models) if additional_models else "",
        })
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


def _selected_slot(workspace_id: str, selection: dict) -> _ConnectionSlot:
    provider = selection.get("connection_id")
    if not isinstance(provider, str) or provider not in EXTRA_LLM_CONNECTIONS:
        raise _changed()
    return _ConnectionSlot(workspace_id, provider)


def _selected_connection(slot: _ConnectionSlot, selection: dict) -> dict:
    connection = slot.read()
    if (not connection or selection.get("revision") != connection["revision"]
            or selection.get("model") not in (connection["model"], *connection["additional_models"])):
        raise _changed()
    if slot.pending_recovery():
        raise _recovery_required()
    return connection


def _selected_credential(slot: _ConnectionSlot) -> str | None:
    if slot.key_field is None:
        return None
    try:
        secret = read_workspace_secret(slot.workspace_id, slot.key_field, fresh=True)
    except WorkspaceSecretStoreError as exc:
        raise _unavailable() from exc
    if not secret:
        raise _key_required()
    return secret


def _key_required() -> LlmConnectionSelectionError:
    return LlmConnectionSelectionError(
        409, "llm_connection_key_required", "这项文字服务尚未保存密钥，请先在设置中补充。",
    )


def _require_thinking_level(provider: str, base_url: str, model: str, thinking_level: str | None) -> None:
    if thinking_level not in model_metadata(provider, base_url, model)["thinking_levels"]:
        raise LlmConnectionSelectionError(
            409, "llm_connection_thinking_unsupported", "该模型不支持所选的思考强度，请重新选择。",
        )


def _default_binding(settings: Settings, selection: dict) -> tuple[str, str, str]:
    provider, model = settings.effective_llm_provider, settings.effective_llm_model
    if (provider, model) != (selection.get("provider"), selection.get("model")):
        raise _changed()
    return provider, settings.effective_llm_base_url, model


def _resolve_default_connection(workspace_id: str, selection: dict, base: Settings) -> Settings:
    thinking_level = selection.get("thinking_level")
    try:
        revision = workspace_connection_revision(workspace_id)
        if not revision or revision != selection.get("revision"):
            raise _changed()
        if pending_workspace_credential_recovery(workspace_id):
            raise WorkspaceCredentialRecoveryRequired()
        observed = observed_workspace_settings(workspace_id, base)
        binding = None
        if not observed.llm_provider_needs_observation:
            binding = _default_binding(observed, selection)
            if thinking_level is not None:
                _require_thinking_level(*binding, thinking_level)
        settings = workspace_settings(workspace_id, base).settings
        if workspace_connection_revision(workspace_id) != revision:
            raise _changed()
        live_binding = _default_binding(settings, selection)
        if binding is not None and live_binding != binding:
            raise _changed()
        if binding is None and thinking_level is not None:
            # A legacy implicit provider can only be identified after the authorized read.
            _require_thinking_level(*live_binding, thinking_level)
    except WorkspaceCredentialRecoveryRequired as exc:
        raise LlmConnectionSelectionError(409, exc.code, str(exc)) from exc
    except (WorkspaceSecretStoreError, OSError, ValueError) as exc:
        raise _unavailable() from exc
    if not settings.llm_configured:
        raise _key_required()
    return settings if thinking_level is None else replace(settings, llm_thinking_level=thinking_level)


def snapshot_workspace_default(workspace_id: str, settings_for: Callable[[str], Settings]) -> tuple[Settings, dict]:
    """Pin the ordinary default for an already authorized task without exposing the selection."""
    try:
        with workspace_connection_lock(workspace_id):
            revision = workspace_connection_revision(workspace_id)
            if not revision:
                raise _changed()
            settings = settings_for(workspace_id)
            if workspace_connection_revision(workspace_id) != revision:
                raise _changed()
            if not settings.effective_llm_api_key and requires_model_api_key(settings):
                raise _key_required()
    except WorkspaceCredentialRecoveryRequired as exc:
        raise LlmConnectionSelectionError(409, exc.code, str(exc)) from exc
    except (WorkspaceSecretStoreError, OSError, ValueError) as exc:
        raise _unavailable() from exc
    return settings, {
        "connection_id": "default", "provider": settings.effective_llm_provider,
        "model": settings.effective_llm_model, "revision": revision,
    }


def resolve_llm_connection(workspace_id: str, selection: dict, base: Settings) -> Settings:
    """Resolve only the exact connection and model selected by the caller."""
    try:
        require_read_only_local_workspace(workspace_id, base)
    except WorkspaceSecretStoreError as exc:
        raise _unavailable() from exc
    with workspace_connection_lock(workspace_id):
        if selection.get("connection_id") == "default":
            return _resolve_default_connection(workspace_id, selection, base)
        slot = _selected_slot(workspace_id, selection)
        connection = _selected_connection(slot, selection)
        thinking_level = selection.get("thinking_level")
        model = selection["model"]
        if thinking_level is not None:
            _require_thinking_level(slot.provider, connection["base_url"], model, thinking_level)
        secret = _selected_credential(slot)
        if read_only_workspace_config_enabled():
            _selected_connection(slot, selection)
        return replace(base, llm_provider=slot.provider, llm_base_url=connection["base_url"], llm_model=model,
                       llm_api_key=secret, llm_api_key_provider=slot.provider, llm_api_key_observation="present" if secret else "missing",
                       deepseek_api_key=None, deepseek_api_key_observation=None, workspace_llm_service_observation=None,
                       llm_thinking_level=thinking_level, llm_connection_origin="extra")


def list_llm_connection_models(workspace_id: str, selection: dict) -> dict:
    slot = _selected_slot(workspace_id, selection)
    lock = workspace_connection_lock(workspace_id)
    with lock:
        connection = _selected_connection(slot, selection)
        url = _MODEL_DIRECTORY_URLS.get(slot.provider)
        if url is None or url != f"{connection['base_url']}/models" or slot.key_field is None:
            raise LlmConnectionSelectionError(
                422, "llm_model_directory_unsupported", "此文字服务没有支持的模型目录，请保留当前设置。",
            )
        secret = _selected_credential(slot)
        if read_only_workspace_config_enabled():
            _selected_connection(slot, selection)
    # Network I/O must not hold the workspace lock or block a connection change.
    assert secret is not None  # This endpoint is restricted to credentialed preset origins.
    models = _fetch_model_directory(url, secret)
    with lock:
        _selected_connection(slot, selection)
    return {"models": models, "connection_id": slot.provider, "revision": connection["revision"]}


def _directory_unavailable() -> LlmConnectionSelectionError:
    return LlmConnectionSelectionError(502, "llm_model_directory_unavailable", "暂时无法读取模型目录，现有设置已保留。")


def _fetch_model_directory(url: str, secret: str, *, transport: httpx.BaseTransport | None = None) -> list[str]:
    deadline = monotonic() + _MODEL_DIRECTORY_TIMEOUT_SECONDS
    try:
        with httpx.Client(
            transport=transport, follow_redirects=False, trust_env=False, timeout=httpx.Timeout(5.0, connect=4.0),
        ) as client, client.stream("GET", url, headers={
            "Authorization": f"Bearer {secret}", "Accept": "application/json", "Accept-Encoding": "identity",
        }) as response:
            if response.status_code in (401, 403):
                raise LlmConnectionSelectionError(
                    502, "llm_model_directory_key_rejected", "服务商拒绝读取模型目录，请核对这项连接的密钥和权限。",
                )
            if response.status_code != 200 or response.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise _directory_unavailable()
            body = bytearray()
            for chunk in response.iter_bytes():
                if len(body) + len(chunk) > _MAX_MODEL_DIRECTORY_BYTES or monotonic() >= deadline:
                    raise _directory_unavailable()
                body.extend(chunk)
        result = json.loads(body)
    except (httpx.HTTPError, ValueError) as exc:
        raise _directory_unavailable() from exc
    if not isinstance(result, dict) or result.get("object") != "list" or not isinstance(result.get("data"), list):
        raise _directory_unavailable()
    models = []
    for entry in result["data"]:
        model = entry.get("id") if isinstance(entry, dict) else None
        if not _model_id(model) or secret in model:
            raise _directory_unavailable()
        models.append(model)
    return list(dict.fromkeys(models))
