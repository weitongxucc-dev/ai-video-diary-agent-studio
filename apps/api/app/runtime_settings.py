from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from pathlib import Path

from app.config import Settings

from app.env_files import (
    write_dotenv_values as write_dotenv_values,
    prepare_dotenv_values,
    commit_prepared_dotenv_values,
    restore_prepared_dotenv_values,
    discard_prepared_dotenv_values,
)
from app.workspace_settings import (
    WORKSPACE_SECRET_FIELDS,
    WorkspaceCredentialRecoveryRequired,
    delete_workspace_secret,
    load_workspace_config,
    observed_workspace_settings,
    pending_workspace_credential_recovery,
    record_workspace_credential_recovery,
    read_workspace_secret_fresh,
    read_only_workspace_config_enabled,
    require_workspace_connections_writable,
    prepare_workspace_config,
    commit_prepared_workspace_config,
    restore_prepared_workspace_config,
    discard_prepared_workspace_config,
    prepare_workspace_secret_changes,
    commit_prepared_workspace_secrets,
    restore_prepared_workspace_secrets,
    workspace_connection_lock,
    workspace_connection_revision,
    workspace_settings,
)

LOCAL_CLIENT_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}


FIELD_TO_ENV = {
    "understanding_runtime_python_path": "UNDERSTANDING_RUNTIME_PYTHON_PATH",
    "native_ocr_worker_path": "NATIVE_OCR_WORKER_PATH",
    "asr_provider": "ASR_PROVIDER",
    "local_whisper_backend": "LOCAL_WHISPER_BACKEND",
    "local_whisper_cli_path": "LOCAL_WHISPER_CLI_PATH",
    "llm_provider": "LLM_PROVIDER",
    "llm_api_key": "LLM_API_KEY",
    "llm_base_url": "LLM_BASE_URL",
    "llm_model": "LLM_MODEL",
    "deepseek_api_key": "DEEPSEEK_API_KEY",
    "deepseek_model": "DEEPSEEK_MODEL",
    "product_hunt_token": "PRODUCT_HUNT_TOKEN",
    "tencentcloud_secret_id": "TENCENTCLOUD_SECRET_ID",
    "tencentcloud_secret_key": "TENCENTCLOUD_SECRET_KEY",
    "tencentcloud_asr_region": "TENCENTCLOUD_ASR_REGION",
    "tencentcloud_asr_engine_model_type": "TENCENTCLOUD_ASR_ENGINE_MODEL_TYPE",
    "local_whisper_python_path": "LOCAL_WHISPER_PYTHON_PATH",
    "local_whisper_model_path": "LOCAL_WHISPER_MODEL_PATH",
    "local_whisper_language": "LOCAL_WHISPER_LANGUAGE",
    "obsidian_vault_path": "OBSIDIAN_VAULT_PATH",
    "hermes_radar_path": "HERMES_RADAR_PATH",
    "video_inbox_path": "VIDEO_INBOX_PATH",
    "video_output_path": "VIDEO_OUTPUT_PATH",
    "draft_output_path": "DRAFT_OUTPUT_PATH",
    "jianying_draft_root_path": "JIANYING_DRAFT_ROOT_PATH",
    "database_path": "DATABASE_PATH",
    "model_root_path": "MODEL_ROOT_PATH",
    "temporary_root_path": "TEMPORARY_ROOT_PATH",
    "draft_background_music_path": "DRAFT_BACKGROUND_MUSIC_PATH",
    "supabase_url": "SUPABASE_URL",
    "supabase_publishable_key": "SUPABASE_PUBLISHABLE_KEY",
    "supabase_jwt_audience": "SUPABASE_JWT_AUDIENCE",
}


def is_local_client_host(host: str | None) -> bool:
    return bool(host and host.lower() in LOCAL_CLIENT_HOSTS)


def runtime_settings_updates(payload: Mapping[str, object]) -> dict[str, str]:
    updates: dict[str, str] = {}
    for field, env_key in FIELD_TO_ENV.items():
        value = payload.get(field)
        if isinstance(value, str) and value.strip():
            updates[env_key] = value.strip()

    if "LLM_API_KEY" in updates:
        provider = payload.get("llm_provider")
        if isinstance(provider, str) and provider.strip():
            updates["LLM_API_KEY_PROVIDER"] = provider.strip().lower()

    topic_source_urls = payload.get("topic_source_urls")
    if isinstance(topic_source_urls, list):
        urls = [
            url.strip()
            for url in topic_source_urls
            if isinstance(url, str) and url.strip()
        ]
        if urls:
            updates["TOPIC_SOURCE_URLS"] = ",".join(urls)
    return updates


def apply_runtime_settings_update(
    env_path: str | Path,
    payload: Mapping[str, object],
    reload_dependencies: Callable[[], None],
) -> bool:
    """Save the device-only public path through the same owned persistence rules."""
    if not _save_runtime_settings(None, Path(env_path), payload):
        return False
    reload_dependencies()
    return True


LLM_KEY_DELETE_ACTION = "delete"


def _llm_secret_deletion(workspace_id: str) -> tuple[list[str], str | None]:
    """Select this connection's credential slots and preserve an inferred DeepSeek route."""
    snapshot = load_workspace_config(workspace_id)
    provider = (snapshot.get("llm_provider") or "").strip().lower()
    owner = (snapshot.get("llm_api_key_provider") or "").strip().lower()
    inferred_provider = None
    if not provider:
        has_dedicated_key = bool(read_workspace_secret_fresh(workspace_id, "deepseek_api_key"))
        key_status = "present" if has_dedicated_key else "missing"
        provider = Settings(deepseek_api_key_observation=key_status).effective_llm_provider
        if has_dedicated_key:
            inferred_provider = provider

    fields = ["deepseek_api_key"] if provider == "deepseek" else []
    if not owner or owner == provider:
        fields.append("llm_api_key")
    return fields, inferred_provider


# 本单只接管文字服务这一组字段。模型盘、媒体目录、ASR、腾讯云、Supabase 这些
# 设备级设置仍走原来的全局 dotenv 路径，不当成工作区文案配置处理。
WORKSPACE_TEXT_FIELDS = ("llm_provider", "llm_base_url", "llm_model", "deepseek_model")


def split_runtime_settings_updates(
    payload: Mapping[str, object],
) -> tuple[dict[str, str], dict[str, str]]:
    """把文字服务更新拆成「进工作区配置快照」和「进系统钥匙串」两份。

    密钥只进钥匙串：快照和 dotenv 都不许出现明文。非文字服务的设置不在这份
    拆分里，它们仍旧走原来的 dotenv 写入路径。
    """
    updates = runtime_settings_updates(payload)
    config_updates: dict[str, str] = {}
    secret_updates: dict[str, str] = {}
    for field in WORKSPACE_TEXT_FIELDS:
        env_key = FIELD_TO_ENV[field]
        if env_key in updates:
            config_updates[field] = updates[env_key]
    for field in WORKSPACE_SECRET_FIELDS:
        env_key = FIELD_TO_ENV[field]
        if env_key in updates:
            secret_updates[field] = updates[env_key]
    if "LLM_API_KEY" in updates:
        provider = updates.get("LLM_API_KEY_PROVIDER")
        if provider:
            config_updates["llm_api_key_provider"] = provider
    return config_updates, secret_updates


def runtime_model_changes_requested(payload: Mapping[str, object]) -> bool:
    config, secrets = split_runtime_settings_updates(payload)
    return bool(config or secrets or payload.get("llm_key_action") == LLM_KEY_DELETE_ACTION)


class LlmConnectionKeyRequired(ValueError):
    """A changed connection would reuse a credential without explicit authorization."""


class LlmConnectionChanged(ValueError):
    """The form no longer describes the workspace's saved connection."""


def require_connection_revision(workspace_id: str, expected: object) -> None:
    if expected is not None and expected != workspace_connection_revision(workspace_id):
        raise LlmConnectionChanged("连接已变化，请重新读取并核对后再继续。")


def _llm_connection(settings: Settings) -> tuple[str, str]:
    return settings.effective_llm_provider, settings.effective_llm_base_url


def _recovery_key_fields(config: Mapping[str, str], secrets: Mapping[str, object]) -> set[str]:
    provider = config.get("llm_provider", "").lower()
    if not provider or not config.get("llm_base_url") or "llm_api_key" not in secrets:
        # An existing generic key could outrank a newly entered legacy key.
        return set()
    fields = {"llm_api_key", "deepseek_api_key"} if provider == "deepseek" else {"llm_api_key"}
    return set(secrets) if fields.issuperset(secrets) else set()


def checked_runtime_settings_payload(
    workspace_id: str, base: Settings, payload: Mapping[str, object],
) -> Mapping[str, object]:
    """Check a connection edit under the host's save lock, before preparing any writes."""
    if read_only_workspace_config_enabled():
        if runtime_model_changes_requested(payload):
            require_workspace_connections_writable()
        return payload
    config, secrets = split_runtime_settings_updates(payload)
    deleting = payload.get("llm_key_action") == LLM_KEY_DELETE_ACTION
    edits_connection = {"llm_provider", "llm_base_url"}.intersection(config)
    may_change_inferred_provider = not deleting and "deepseek_api_key" in secrets
    pending = pending_workspace_credential_recovery(workspace_id) if (config or secrets or deleting) else frozenset()
    if pending:
        if deleting:
            saved = observed_workspace_settings(workspace_id, base)
            if (("llm_provider" in config and config["llm_provider"].lower() != saved.llm_provider)
                    or ("llm_base_url" in config and config["llm_base_url"].rstrip("/") != (
                        saved.llm_base_url or (saved.effective_llm_base_url if saved.llm_provider else None)
                    ))):
                raise LlmConnectionKeyRequired("请单独移除原连接的密钥，然后再修改连接。")
            return payload
        if pending.intersection(_recovery_key_fields(config, secrets)):
            return payload
        raise WorkspaceCredentialRecoveryRequired()
    if not edits_connection and not may_change_inferred_provider:
        return payload
    if not deleting and "llm_provider" in config and "llm_api_key" in secrets:
        return payload

    def proposed(current: Settings) -> Settings:
        return replace(current, **config, **({} if deleting else secrets))

    # Do not read the keychain on a same-connection save, or if neither possible
    # legacy provider can select a saved key at the new address.
    saved = observed_workspace_settings(workspace_id, base)
    possible_current = (
        replace(saved, deepseek_api_key_observation="missing"),
        replace(saved, deepseek_api_key_observation="present"),
    )
    for current in possible_current:
        candidate = proposed(current)
        if not deleting and "deepseek_api_key" in secrets:
            candidate = replace(candidate, deepseek_api_key_observation="present")
        if _llm_connection(current) != _llm_connection(candidate) and (
            deleting or "llm_api_key" in secrets or candidate._llm_key_fields()
        ):
            break
    else:
        return payload

    current = workspace_settings(workspace_id, base).settings
    candidate = proposed(current)
    if _llm_connection(current) == _llm_connection(candidate):
        return payload
    if deleting:
        raise LlmConnectionKeyRequired("请单独移除原连接的密钥，然后再修改连接。")
    if "llm_api_key" in secrets:
        # A generic key entered with an address-only edit must bind to the
        # resolved target provider, even for an inferred legacy connection.
        return {**payload, "llm_provider": candidate.effective_llm_provider}

    selected = next((field for field in candidate._llm_key_fields() if getattr(candidate, field)), None)
    if selected and selected not in secrets:
        message = (
            "此本机连接可免密使用。请先单独移除原连接的密钥，再保存新地址。"
            if candidate.llm_allows_anonymous_local else
            "请填写目标连接的密钥后再保存。"
        )
        raise LlmConnectionKeyRequired(message)
    return payload


def apply_workspace_runtime_settings_update(
    workspace_id: str,
    payload: Mapping[str, object],
    reload_dependencies: Callable[[], None],
) -> bool:
    """按工作区保存文字服务配置。

    密钥先落系统钥匙串再写配置：钥匙串失败就整单失败，绝不退回明文文件，
    也不会出现「配置显示已保存、密钥其实没存」的状态。

    删除走同一个保存路由的显式动作字段 `llm_key_action=delete`。没传动作字段
    时，密钥输入框留空表示「不改」，不能因为空输入把已存的密钥删掉。
    """
    with workspace_connection_lock(workspace_id):
        changed = _save_runtime_settings(workspace_id, None, payload)
    if not changed:
        return False
    reload_dependencies()
    return True


class RuntimeSettingsSaveError(RuntimeError):
    """A rejected persistence operation whose recovery could not be verified."""
    def __init__(self, original: Exception, failures: list[tuple[str, Exception]]) -> None:
        self.original = original
        self.failures = tuple(failures)
        super().__init__("配置保存失败，恢复未完成；请检查设置。涉及：" + "、".join(name for name, _ in failures))


def device_runtime_settings_values(payload: Mapping[str, object]) -> dict[str, object]:
    return {name: value for name, value in payload.items()
        if name not in WORKSPACE_TEXT_FIELDS and name not in WORKSPACE_SECRET_FIELDS
        and name not in {"llm_key_action", "expected_connection_revision"}}


def apply_runtime_settings_save(workspace_id: str, env_path: str | Path, payload: Mapping[str, object]) -> bool:
    """Coordinate this local combined save; runtime activation stays with main."""
    # The HTTP caller already owns the reload lock and has quiesced its drivers.
    # Retain the workspace lock through publication or rollback, then release it
    # before the caller activates the runtime again.
    with workspace_connection_lock(workspace_id):
        return _save_runtime_settings(workspace_id, Path(env_path), payload)


def _save_runtime_settings(workspace_id: str | None, env_path: Path | None, payload: Mapping[str, object]) -> bool:
    if read_only_workspace_config_enabled() and runtime_model_changes_requested(payload):
        require_workspace_connections_writable()
    secret_plan = workspace_plan = device_plan = None
    pin_provider_before_deletion = False
    recovery_started = False
    prior_recovery: frozenset[str] = frozenset()
    resolved_recovery: frozenset[str] = frozenset()
    device_cleanup_attempted = workspace_cleanup_attempted = False
    device_cleanup_complete = workspace_cleanup_complete = False
    try:
        if workspace_id is not None:
            require_connection_revision(workspace_id, payload.get("expected_connection_revision"))
        deleting = workspace_id is not None and str(payload.get("llm_key_action", "")) == LLM_KEY_DELETE_ACTION
        config_updates, secret_updates = split_runtime_settings_updates(payload) if workspace_id is not None else ({}, {})
        if workspace_id is not None and (config_updates or secret_updates or deleting):
            prior_recovery = pending_workspace_credential_recovery(workspace_id)
        inferred_provider = None
        if deleting:
            if prior_recovery:
                saved = load_workspace_config(workspace_id)
                if "deepseek_api_key" in prior_recovery and not saved.get("llm_provider"):
                    raise WorkspaceCredentialRecoveryRequired()
            fields, inferred_provider = _llm_secret_deletion(workspace_id)
            if (prior_recovery and "llm_api_key" in fields and not saved.get("llm_api_key_provider")
                    and read_workspace_secret_fresh(workspace_id, "llm_api_key")):
                raise WorkspaceCredentialRecoveryRequired()
            secret_updates = dict.fromkeys(fields)
            config_updates.pop("llm_api_key_provider", None)
        if prior_recovery and (config_updates or secret_updates or deleting):
            covered = set(secret_updates) if deleting else _recovery_key_fields(config_updates, secret_updates)
            resolved_recovery = prior_recovery.intersection(covered)
            if not resolved_recovery:
                raise WorkspaceCredentialRecoveryRequired()

        if secret_updates:
            secret_plan = prepare_workspace_secret_changes(workspace_id, secret_updates)
            if deleting:
                if "llm_api_key" in secret_plan.originals and any(secret_plan.originals.values()):
                    config_updates["llm_api_key_provider"] = ""
                if inferred_provider and secret_plan.originals.get("deepseek_api_key"):
                    config_updates["llm_provider"] = inferred_provider
                    pin_provider_before_deletion = True
        # Reuse the same config file generation for a credential-only mutation;
        # the file captures no credential data.
        if config_updates or (secret_plan is not None and secret_plan.updates != secret_plan.originals):
            workspace_plan = prepare_workspace_config(workspace_id, config_updates)
        device_values = device_runtime_settings_values(payload) if workspace_id is not None else payload
        env_updates = runtime_settings_updates(device_values) if env_path is not None else {}
        if env_updates:
            device_plan = prepare_dotenv_values(env_path, env_updates)
        if secret_plan is not None:
            affected = frozenset(field for field, value in secret_plan.updates.items()
                                 if value is not None or secret_plan.originals[field] is not None)
            if affected or resolved_recovery:
                recovery_started = True
                record_workspace_credential_recovery(workspace_id, prior_recovery | affected)
        if workspace_plan is not None and pin_provider_before_deletion:
            # Keep the effective provider fixed before removing the key that
            # previously selected it. Surviving credentials keep their owner.
            commit_prepared_workspace_config(workspace_plan)
        if secret_plan is not None:
            commit_prepared_workspace_secrets(secret_plan)
        if workspace_plan is not None and not pin_provider_before_deletion:
            commit_prepared_workspace_config(workspace_plan)
        if device_plan is not None:
            commit_prepared_dotenv_values(device_plan)
        if device_plan is not None:
            device_cleanup_attempted = True
            discard_prepared_dotenv_values(device_plan)
            device_cleanup_complete = True
        if workspace_plan is not None:
            workspace_cleanup_attempted = True
            discard_prepared_workspace_config(workspace_plan)
            workspace_cleanup_complete = True
    except Exception as original:
        failures = []
        first_error = original
        if isinstance(original, ExceptionGroup):
            first_error = original.exceptions[0]
            failures.append(("预备临时文件", original))
        if device_cleanup_attempted and not device_cleanup_complete:
            failures.append(("设备临时文件", original))
        if workspace_cleanup_attempted and not workspace_cleanup_complete:
            failures.append(("工作区临时文件", original))
        if device_plan is not None:
            try:
                restore_prepared_dotenv_values(device_plan)
            except Exception as exc:
                failures.append(("设备配置", exc))
        connection_restored = True

        def restore_workspace_config() -> None:
            nonlocal connection_restored
            if workspace_plan is not None:
                try:
                    restore_prepared_workspace_config(workspace_plan)
                except Exception as exc:
                    connection_restored = False
                    failures.append(("工作区配置", exc))

        if not pin_provider_before_deletion:
            restore_workspace_config()
        if secret_plan is not None:
            try:
                restore_prepared_workspace_secrets(secret_plan)
            except Exception as exc:
                connection_restored = False
                failures.append(("工作区密钥", exc))
                if pin_provider_before_deletion:
                    # Restoring implicit selection without its dedicated key
                    # would revive another connection at the old address.
                    failures.append(("工作区配置", RuntimeError("原密钥未恢复，已保留原连接归属。")))
            else:
                if pin_provider_before_deletion:
                    restore_workspace_config()
        if device_plan is not None and not device_cleanup_attempted:
            try:
                discard_prepared_dotenv_values(device_plan)
            except Exception as exc:
                failures.append(("设备临时文件", exc))
        if workspace_plan is not None and not workspace_cleanup_attempted:
            try:
                discard_prepared_workspace_config(workspace_plan)
            except Exception as exc:
                failures.append(("工作区临时文件", exc))
        if recovery_started and connection_restored:
            try:
                record_workspace_credential_recovery(workspace_id, prior_recovery, verified=True)
            except Exception as exc:
                failures.append(("连接恢复记录", exc))
        if failures:
            raise RuntimeSettingsSaveError(first_error, failures) from ExceptionGroup(
                "settings persistence and recovery failed", [original, *(exc for _, exc in failures)])
        raise
    if recovery_started:
        try:
            record_workspace_credential_recovery(workspace_id, prior_recovery - resolved_recovery, verified=True)
        except Exception as exc:
            raise RuntimeSettingsSaveError(exc, [("连接恢复记录", exc)]) from exc
    return bool(deleting or secret_plan is not None or workspace_plan is not None or device_plan is not None)


def delete_workspace_runtime_secrets(
    workspace_id: str,
    fields: Iterable[str],
) -> list[str]:
    """删掉指定工作区的文字服务密钥，返回真的删掉的字段。"""
    with workspace_connection_lock(workspace_id):
        return [field for field in fields if delete_workspace_secret(workspace_id, field)]
