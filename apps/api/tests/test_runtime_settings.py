from fastapi.testclient import TestClient
import pytest

import app.main as main_module
from app import env_files
from app.config import StorageConfigurationError, validate_storage_configuration
from app.runtime_settings import runtime_settings_updates


@pytest.fixture(autouse=True)
def synthetic_env_root(tmp_path, monkeypatch):
    monkeypatch.setattr(env_files, "_repo_root", lambda: tmp_path / "repo")


def test_runtime_settings_updates_maps_known_fields_and_skips_blank_values():
    updates = runtime_settings_updates(
        {
            "deepseek_api_key": "   ",
            "deepseek_model": " deepseek-v4-flash ",
            "obsidian_vault_path": "/Users/example/Vault",
            "model_root_path": "/Volumes/Models/AI视频日记/models",
            "unknown_field": "ignored",
            "topic_source_urls": [
                " https://watcha.cn/ ",
                "",
                "https://example.com/feed",
            ],
        }
    )

    assert updates == {
        "DEEPSEEK_MODEL": "deepseek-v4-flash",
        "OBSIDIAN_VAULT_PATH": "/Users/example/Vault",
        "MODEL_ROOT_PATH": "/Volumes/Models/AI视频日记/models",
        "TOPIC_SOURCE_URLS": "https://watcha.cn/,https://example.com/feed",
    }


def test_runtime_settings_supports_openai_compatible_provider_fields():
    updates = runtime_settings_updates(
        {
            "llm_provider": " openrouter ",
            "llm_api_key": " sk-or-secret ",
            "llm_base_url": " https://openrouter.ai/api/v1 ",
            "llm_model": " anthropic/claude-sonnet-4.6 ",
            "temporary_root_path": " /Volumes/Media/AI视频日记/temporary ",
        }
    )

    assert updates == {
        "LLM_PROVIDER": "openrouter",
        "LLM_API_KEY": "sk-or-secret",
        "LLM_API_KEY_PROVIDER": "openrouter",
        "LLM_BASE_URL": "https://openrouter.ai/api/v1",
        "LLM_MODEL": "anthropic/claude-sonnet-4.6",
        "TEMPORARY_ROOT_PATH": "/Volumes/Media/AI视频日记/temporary",
    }


def test_minimax_domestic_default_preserves_explicit_addresses_and_deepseek():
    from app.config import Settings

    assert Settings().effective_llm_base_url == "https://api.minimax.cn/v1"
    assert Settings().effective_llm_model == "MiniMax-M3"
    for address in ("https://api.minimax.io/v1", "https://example.com/custom/v1"):
        assert Settings(llm_provider="minimax", llm_base_url=address).effective_llm_base_url == address
        updates = runtime_settings_updates({"llm_provider": "minimax", "llm_base_url": address})
        assert updates["LLM_BASE_URL"] == address
    assert Settings(llm_provider="deepseek").effective_llm_base_url == "https://api.deepseek.com"
    assert Settings(deepseek_api_key="synthetic-deepseek").effective_llm_provider == "deepseek"


def test_model_runtime_defaults_follow_configured_model_root(monkeypatch):
    from app.config import Settings

    monkeypatch.setenv("MODEL_ROOT_PATH", "/Volumes/Models/AI视频日记/models")
    monkeypatch.delenv("MODEL_RUNTIME_PYTHON_PATH", raising=False)

    settings = Settings.from_env()

    assert settings.model_root_path == "/Volumes/Models/AI视频日记/models"
    assert (
        settings.model_runtime_python_path
        == "/Volumes/Models/AI视频日记/model-runtime/bin/python"
    )


def test_unconfigured_missing_model_root_keeps_operating_system_temp(tmp_path, monkeypatch):
    import tempfile

    from app.config import Settings, configure_process_temporary_directory

    original_tempdir = tempfile.tempdir
    monkeypatch.delenv("TMPDIR", raising=False)
    tempfile.tempdir = None
    try:
        selected = configure_process_temporary_directory(
            Settings(model_root_path=str(tmp_path / "missing" / "models"))
        )
        assert selected.is_dir()
        assert "missing" not in str(selected)
    finally:
        tempfile.tempdir = original_tempdir


@pytest.mark.parametrize("configure_model_root", [False, True])
def test_temp_setup_rejects_unmounted_volume_even_when_parent_directory_exists(monkeypatch, configure_model_root):
    import os
    import tempfile
    from pathlib import Path
    from app.config import Settings, configure_process_temporary_directory

    base = Path("/Volumes/AI-video-offline-test/project")
    root = base / "temporary"
    old_is_dir = Path.is_dir
    monkeypatch.setattr(Path, "is_dir", lambda path: True if path == base else old_is_dir(path))
    monkeypatch.setattr(Path, "is_mount", lambda path: False)

    def unexpected_write(*args, **kwargs):
        raise AssertionError("Missing external volume must not create local directories")

    monkeypatch.setattr(Path, "mkdir", unexpected_write)
    before_env = os.environ.get("TMPDIR")
    before_tempdir = tempfile.tempdir
    settings = (
        Settings(model_root_path=str(base / "models"), model_root_path_configured=True)
        if configure_model_root else Settings(temporary_root_path=str(root))
    )
    with pytest.raises(FileNotFoundError, match="外接存储未挂载"):
        configure_process_temporary_directory(settings)
    assert os.environ.get("TMPDIR") == before_env
    assert tempfile.tempdir == before_tempdir


def test_external_storage_validation_fails_closed_without_mount_or_directory_creation(tmp_path, monkeypatch):
    import app.config as config

    volume = tmp_path / "external"
    configured = volume / "video-output"
    monkeypatch.setattr(config, "_external_volume", lambda path: volume if str(path).startswith(str(volume)) else None)
    monkeypatch.setattr(config.os.path, "ismount", lambda _path: False)

    with pytest.raises(StorageConfigurationError, match="外接存储未挂载"):
        validate_storage_configuration(
            config.Settings(video_output_path=str(configured)),
            {"video_output_path": str(configured)},
        )
    assert not configured.exists()


def test_external_storage_validation_checks_writable_and_free_space(tmp_path, monkeypatch):
    import shutil
    import app.config as config

    volume = tmp_path / "external"
    output = volume / "video-output"
    output.mkdir(parents=True)
    monkeypatch.setattr(config, "_external_volume", lambda path: volume if str(path).startswith(str(volume)) else None)
    monkeypatch.setattr(config.os.path, "ismount", lambda _path: True)
    monkeypatch.setattr(config, "_storage_write_probe", lambda _path: (_ for _ in ()).throw(
        StorageConfigurationError("存储目录不可写")
    ))
    with pytest.raises(StorageConfigurationError, match="不可写"):
        validate_storage_configuration(config.Settings(video_output_path=str(output)))

    monkeypatch.setattr(config, "_storage_write_probe", lambda _path: None)
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: shutil._ntuple_diskusage(10, 10, 0))
    with pytest.raises(StorageConfigurationError, match="空间不足"):
        validate_storage_configuration(config.Settings(video_output_path=str(output)))


def test_startup_can_recover_read_only_video_inbox_without_relaxing_storage_validation(tmp_path, monkeypatch):
    import errno
    from pathlib import Path

    import app.config as config

    volume = tmp_path / "external"
    inbox = volume / "inbox"
    inbox.mkdir(parents=True)
    monkeypatch.setattr(config, "_external_volume", lambda path: volume if path.is_relative_to(volume) else None)
    monkeypatch.setattr(config.os.path, "ismount", lambda _path: True)
    original_touch = Path.touch

    def touch(path, *args, **kwargs):
        if path.parent == inbox:
            raise PermissionError(errno.EACCES, "Permission denied", path)
        return original_touch(path, *args, **kwargs)

    monkeypatch.setattr(Path, "touch", touch)
    settings = config.Settings(video_inbox_path=str(inbox))

    validate_storage_configuration(settings, allow_read_only_video_inbox=True)
    with pytest.raises(StorageConfigurationError, match="存储目录不可写"):
        validate_storage_configuration(settings)
    with pytest.raises(StorageConfigurationError, match="存储目录不可写"):
        validate_storage_configuration(
            config.Settings(database_path=str(inbox / "studio.sqlite3"), video_inbox_path=str(inbox)),
            allow_read_only_video_inbox=True,
        )


def test_runtime_settings_updates_omits_empty_topic_source_urls():
    updates = runtime_settings_updates(
        {
            "topic_source_urls": [" ", ""],
            "video_output_path": " /tmp/output ",
        }
    )

    assert updates == {"VIDEO_OUTPUT_PATH": "/tmp/output"}


def test_runtime_settings_endpoint_rejects_non_local_clients(tmp_path, monkeypatch):
    env_path = tmp_path / ".env"
    reloaded = False

    def capture_reload():
        nonlocal reloaded
        reloaded = True

    monkeypatch.setattr(main_module, "runtime_env_path", env_path)
    monkeypatch.setattr(main_module, "_reload_runtime_dependencies", capture_reload)

    remote_client = TestClient(
        main_module.app,
        client=("203.0.113.10", 50000),
    )
    response = remote_client.post(
        "/api/settings/runtime",
        json={"deepseek_model": "deepseek-v4-flash"},
    )

    assert response.status_code == 403
    assert not env_path.exists()
    assert reloaded is False


def test_runtime_settings_endpoint_rejects_external_storage_before_persistence(tmp_path, monkeypatch):
    env_path = tmp_path / ".env"
    env_path.write_text("VIDEO_OUTPUT_PATH=/existing/output\n")
    monkeypatch.setattr(main_module, "runtime_env_path", env_path)
    monkeypatch.setattr(
        main_module,
        "validate_storage_configuration",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            StorageConfigurationError("外接存储未挂载")
        ),
    )

    response = TestClient(main_module.app, client=("127.0.0.1", 50000)).post(
        "/api/settings/runtime",
        json={"video_output_path": "/Volumes/Missing/AI视频日记/output"},
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "外接存储未挂载"
    assert env_path.read_text() == "VIDEO_OUTPUT_PATH=/existing/output\n"


def test_runtime_settings_updates_maps_draft_background_music_path():
    updates = runtime_settings_updates(
        {
            "draft_background_music_path": " /Users/example/bgm.mp3 ",
        }
    )
    assert updates == {"DRAFT_BACKGROUND_MUSIC_PATH": "/Users/example/bgm.mp3"}


def test_runtime_settings_response_includes_bgm_path_when_configured(tmp_path, monkeypatch):
    from app.config import Settings

    settings = Settings(draft_background_music_path="/tmp/bgm.mp3")
    monkeypatch.setattr(main_module, "settings", settings)
    monkeypatch.setattr(main_module, "_workspace_settings_for", lambda workspace_id: settings)
    monkeypatch.setattr(main_module, "repo", main_module.repo)

    client = TestClient(main_module.app, client=("127.0.0.1", 50000))
    response = client.get("/api/settings/runtime")
    assert response.status_code == 200
    data = response.json()
    settings_entries = data["settings"]
    bgm_entry = next(
        (s for s in settings_entries if s["name"] == "DRAFT_BACKGROUND_MUSIC_PATH"),
        None,
    )
    assert bgm_entry is not None
    assert bgm_entry["configured"] is True
    assert bgm_entry["value"] == "/tmp/bgm.mp3"
    assert bgm_entry["secret"] is False


def test_local_web_origins_can_call_the_api_but_remote_origins_cannot():
    client = TestClient(main_module.app, client=("127.0.0.1", 50000))
    headers = {
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type",
    }

    for origin in ("http://localhost:4179", "http://127.0.0.1:4179"):
        response = client.options(
            "/api/creation-tasks/example/edits/preview",
            headers={**headers, "Origin": origin},
        )
        assert response.status_code == 200
        assert response.headers["access-control-allow-origin"] == origin

    response = client.options(
        "/api/creation-tasks/example/edits/preview",
        headers={**headers, "Origin": "https://example.com"},
    )
    assert response.status_code == 400
    assert "access-control-allow-origin" not in response.headers


def test_runtime_settings_response_includes_bgm_path_when_unconfigured(tmp_path, monkeypatch):
    from app.config import Settings

    settings = Settings(draft_background_music_path=None)
    monkeypatch.setattr(main_module, "settings", settings)
    monkeypatch.setattr(main_module, "repo", main_module.repo)

    client = TestClient(main_module.app, client=("127.0.0.1", 50000))
    response = client.get("/api/settings/runtime")
    assert response.status_code == 200
    data = response.json()
    settings_entries = data["settings"]
    bgm_entry = next(
        (s for s in settings_entries if s["name"] == "DRAFT_BACKGROUND_MUSIC_PATH"),
        None,
    )
    assert bgm_entry is not None
    assert bgm_entry["configured"] is False
    assert bgm_entry["value"] is None


def test_runtime_settings_endpoint_persists_and_returns_bgm_path(tmp_path, monkeypatch):
    """POST /api/settings/runtime accepts draft_background_music_path,
    persists it to the runtime env file, and returns it in the response."""
    env_path = tmp_path / ".env"

    # Bind the actual IO owner to the synthetic file for both read and write.
    monkeypatch.setattr(main_module, "runtime_env_path", env_path)
    monkeypatch.setattr(env_files, "_resolve_dotenv_path", lambda: env_path)
    monkeypatch.setattr(main_module, "current_workspace_id", lambda request: "combined-save-test")
    activations = []
    activate = main_module._activate_runtime_reload
    def observed_activation(prepared, drivers):
        activations.append(prepared)
        return activate(prepared, drivers)
    monkeypatch.setattr(main_module, "_activate_runtime_reload", observed_activation)

    client = TestClient(main_module.app, client=("127.0.0.1", 50000))

    response = client.post(
        "/api/settings/runtime",
        json={"draft_background_music_path": "/Users/test/bgm.mp3",
            "llm_provider": "deepseek", "llm_model": "synthetic-combined-model", "llm_api_key": "synthetic-combined-key"},
    )
    assert response.status_code == 200

    # Response includes the field
    data = response.json()
    settings_entries = data["settings"]
    bgm_entry = next(
        (s for s in settings_entries if s["name"] == "DRAFT_BACKGROUND_MUSIC_PATH"),
        None,
    )
    assert bgm_entry is not None
    assert bgm_entry["configured"] is True
    assert bgm_entry["value"] == "/Users/test/bgm.mp3"
    assert bgm_entry["secret"] is False

    # env file was written with the correct key
    assert env_path.exists()
    env_content = env_path.read_text()
    assert "DRAFT_BACKGROUND_MUSIC_PATH=/Users/test/bgm.mp3" in env_content
    assert "synthetic-combined-key" not in env_content
    assert len(activations) == 1
    actual = main_module._workspace_settings_for("combined-save-test")
    assert actual.effective_llm_model == "synthetic-combined-model"
    assert actual.effective_llm_api_key == "synthetic-combined-key"


def test_blank_runtime_save_preserves_unobserved_legacy_deepseek(tmp_path, monkeypatch, workspace_secrets_tool_double):
    from app import workspace_settings as workspace

    workspace_id = "legacy-connection-save"
    env_path = tmp_path / ".env"
    monkeypatch.setattr(main_module, "runtime_env_path", env_path)
    monkeypatch.setattr(env_files, "_resolve_dotenv_path", lambda: env_path)
    monkeypatch.setattr(main_module, "current_workspace_id", lambda request: workspace_id)
    old_key = "synthetic-old-deepseek"
    workspace_secrets_tool_double.items[(workspace_id, workspace._service_name(workspace_id, "deepseek_api_key"))] = old_key
    calls = []

    def record(arguments, *, command_input=None):
        calls.append(arguments[0])
        return workspace_secrets_tool_double.run(arguments, command_input=command_input)

    monkeypatch.setattr(workspace, "_run_security", record)
    client = TestClient(main_module.app, client=("127.0.0.1", 50000))
    before = client.get("/api/settings/runtime")
    assert before.status_code == 200
    fields = {item["name"]: item["value"] for item in before.json()["settings"]}
    assert fields["LLM_PROVIDER"] is fields["LLM_BASE_URL"] is fields["LLM_MODEL"] is None
    blank = client.post("/api/settings/runtime", json={})
    assert blank.status_code == 200, blank.text
    assert not workspace.workspace_config_path(workspace_id).exists()
    assert calls == []
    original = main_module._workspace_settings_for(workspace_id)
    assert original.effective_llm_provider == "deepseek" and original.effective_llm_api_key == old_key

    changed = client.post("/api/settings/runtime", json={
        "llm_provider": "minimax", "llm_model": "MiniMax-M3", "llm_base_url": "https://api.minimax.cn/v1",
        "llm_api_key": "synthetic-new-minimax",
    })
    assert changed.status_code == 200, changed.text
    explicit = main_module._workspace_settings_for(workspace_id)
    assert explicit.effective_llm_provider == "minimax" and explicit.effective_llm_api_key == "synthetic-new-minimax"
    assert workspace.read_workspace_secret_fresh(workspace_id, "deepseek_api_key") == old_key


@pytest.mark.parametrize(("provider", "key_owner", "field", "target"), [
    ("minimax", "minimax", "llm_api_key", {"llm_base_url": "https://service-b.invalid/v1"}),
    ("minimax", "minimax", "llm_api_key", {"llm_base_url": "https://service-a.invalid/account-b/v1"}),
    ("minimax", None, "llm_api_key", {"llm_provider": "openai"}),
    ("deepseek", None, "deepseek_api_key", {"llm_base_url": "https://service-b.invalid/v1"}),
    (None, "deepseek", "llm_api_key", {"deepseek_api_key": "synthetic-new-dedicated-key"}),
    ("minimax", "minimax", "llm_api_key", {"llm_key_action": "delete", "llm_base_url": "https://service-b.invalid/v1"}),
    ("minimax", "minimax", "llm_api_key", {"llm_key_action": "delete", "llm_provider": "openai"}),
    ("minimax", None, "llm_api_key", {"llm_provider": "ollama", "llm_base_url": "http://127.0.0.1:11434/v1"}),
])
def test_connection_rebind_is_rejected_under_the_save_lock_before_preparation(
        tmp_path, monkeypatch, workspace_secrets_tool_double, provider, key_owner, field, target):
    from app import workspace_settings as workspace
    from app import runtime_settings

    workspace_id = "connection-save-guard"
    env_path = tmp_path / "device.env"
    env_path.write_text("VIDEO_OUTPUT_PATH=/existing/output\n")
    monkeypatch.setattr(main_module, "runtime_env_path", env_path)
    monkeypatch.setattr(main_module, "current_workspace_id", lambda _: workspace_id)
    config = {"llm_base_url": "https://service-a.invalid/v1", "llm_model": "old-model"}
    if provider:
        config["llm_provider"] = provider
    if key_owner:
        config["llm_api_key_provider"] = key_owner
    workspace.save_workspace_config(workspace_id, config)
    workspace.save_workspace_secret(workspace_id, field, "synthetic-source-key")
    config_path = workspace.workspace_config_path(workspace_id)
    before = config_path.read_bytes(), env_path.read_bytes(), dict(workspace_secrets_tool_double.items)
    workspace_reader = runtime_settings.workspace_settings

    def read_under_save_lock(*args):
        assert main_module._runtime_reload_lock._is_owned()
        return workspace_reader(*args)

    monkeypatch.setattr(runtime_settings, "workspace_settings", read_under_save_lock)
    monkeypatch.setattr(main_module, "_prepare_runtime_reload", lambda *_: pytest.fail("rejected save prepared writes"))

    client = TestClient(main_module.app, client=("127.0.0.1", 50000))
    revision = client.get("/api/settings/runtime").json()["connection_revision"]
    response = client.post("/api/settings/runtime", json={
        "expected_connection_revision": revision,
        **target, "llm_api_key": " ", "llm_model": "new-model",
        "draft_background_music_path": "/tmp/fixture-bgm.wav",
    })
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["error"] == "llm_connection_key_required"
    assert "synthetic-source-key" not in response.text
    assert (config_path.read_bytes(), env_path.read_bytes(), workspace_secrets_tool_double.items) == before
    current = main_module._workspace_settings_for(workspace_id)
    assert current.llm_model == "old-model"
    assert current.effective_llm_api_key == ("synthetic-source-key" if provider else None)


@pytest.mark.parametrize("second_save", ["connection", "credential_only"])
def test_stale_connection_revision_cannot_delete_another_tabs_key(
        tmp_path, monkeypatch, workspace_secrets_tool_double, second_save):
    from app import workspace_settings as workspace

    workspace_id = "revision-guard"
    other_id = "revision-guard-other"
    env_path = tmp_path / "device.env"
    monkeypatch.setattr(main_module, "runtime_env_path", env_path)
    monkeypatch.setattr(env_files, "_resolve_dotenv_path", lambda: env_path)
    monkeypatch.setattr(main_module, "current_workspace_id", lambda request: request.headers.get("Test-Workspace", workspace_id))
    original_url = "https://original.invalid/v1"
    workspace.save_workspace_config(workspace_id, {"llm_base_url": original_url})
    workspace_secrets_tool_double.items[(workspace_id, workspace._service_name(workspace_id, "deepseek_api_key"))] = "synthetic-original"
    client = TestClient(main_module.app, client=("127.0.0.1", 50000))
    path = "/api/settings/runtime"

    first = client.get(path).json()
    old_revision = first["connection_revision"]
    assert old_revision and len(old_revision) == 64
    fields = {item["name"]: item["value"] for item in first["settings"]}
    assert fields["LLM_PROVIDER"] is None and fields["LLM_BASE_URL"] == original_url
    other_revision = client.get(path, headers={"Test-Workspace": other_id}).json()["connection_revision"]
    assert other_revision and other_revision != old_revision
    with workspace.workspace_connection_lock(workspace_id):
        busy = client.get(path)
        assert busy.status_code == 200 and busy.json()["connection_revision"] is None

    updated = {"deepseek_api_key": "synthetic-latest"}
    if second_save == "connection":
        updated.update(llm_provider="minimax", llm_base_url="https://latest.invalid/v1", llm_api_key="synthetic-latest")
        updated.pop("deepseek_api_key")
    saved = client.post(path, json={**updated, "expected_connection_revision": old_revision})
    assert saved.status_code == 200, saved.text
    latest = saved.json()["connection_revision"]
    assert latest and latest != old_revision
    assert client.get(path).json()["connection_revision"] == latest
    config_path = workspace.workspace_config_path(workspace_id)
    before = config_path.read_bytes(), config_path.stat().st_ino, dict(workspace_secrets_tool_double.items)

    for stale_revision in (None, "", old_revision, other_revision):
        with monkeypatch.context() as reject_writes:
            reject_writes.setattr(main_module, "_prepare_runtime_reload", lambda *_: pytest.fail("stale save prepared writes"))
            params = {"llm_key_action": "delete"}
            if stale_revision is not None:
                params["expected_connection_revision"] = stale_revision
            refused = client.post(path, json=params)
        assert refused.status_code == 409
        assert refused.json()["detail"]["error"] == "llm_connection_changed"
        assert "synthetic-latest" not in refused.text
        assert (config_path.read_bytes(), config_path.stat().st_ino, workspace_secrets_tool_double.items) == before
        assert not env_path.exists()

    deleted = client.post(path, json={"llm_key_action": "delete", "expected_connection_revision": latest})
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["connection_revision"] != latest
    assert main_module._workspace_settings_for(workspace_id).effective_llm_api_key is None


@pytest.mark.parametrize("saved_provider", [None, "deepseek"])
def test_delete_keeps_original_connection_and_another_providers_key(
        tmp_path, monkeypatch, workspace_secrets_tool_double, saved_provider):
    from app import workspace_settings as workspace

    workspace_id = "isolated-delete-binding"
    env_path = tmp_path / "device.env"
    monkeypatch.setattr(main_module, "runtime_env_path", env_path)
    monkeypatch.setattr(env_files, "_resolve_dotenv_path", lambda: env_path)
    monkeypatch.setattr(main_module, "current_workspace_id", lambda _: workspace_id)
    target = "https://saved-deepseek.invalid/v1"
    config = {"llm_base_url": target, "llm_model": "saved-model", "llm_api_key_provider": "minimax"}
    if saved_provider:
        config["llm_provider"] = saved_provider
    workspace.save_workspace_config(workspace_id, config)
    workspace.save_workspace_secret(workspace_id, "deepseek_api_key", "synthetic-deepseek")
    workspace.save_workspace_secret(workspace_id, "llm_api_key", "synthetic-minimax")
    client = TestClient(main_module.app, client=("127.0.0.1", 50000))
    config_path = workspace.workspace_config_path(workspace_id)

    for _ in range(2):
        revision = client.get("/api/settings/runtime").json()["connection_revision"]
        response = client.post("/api/settings/runtime", json={
            "llm_key_action": "delete", "expected_connection_revision": revision,
        })
        assert response.status_code == 200, response.text
        assert "synthetic-deepseek" not in response.text and "synthetic-minimax" not in response.text
        current = main_module._workspace_settings_for(workspace_id)
        assert (current.effective_llm_provider, current.effective_llm_base_url, current.effective_llm_model) == (
            "deepseek", target, "saved-model",
        )
        assert current.effective_llm_api_key is None
        assert workspace.read_workspace_secret_fresh(workspace_id, "deepseek_api_key") is None
        assert workspace.read_workspace_secret_fresh(workspace_id, "llm_api_key") == "synthetic-minimax"
        assert workspace.load_workspace_config(workspace_id)["llm_api_key_provider"] == "minimax"

    assert config_path.exists() and not env_path.exists()


def test_runtime_settings_HTTP_reports_incomplete_secret_restoration(tmp_path, monkeypatch):
    import subprocess
    from pathlib import Path
    from app import workspace_settings
    from workspace_secret_test_fixtures import security_command
    workspace_id = "incomplete-save-test"
    env_path = tmp_path / "device.env"
    monkeypatch.setattr(main_module, "runtime_env_path", env_path)
    monkeypatch.setattr(env_files, "_resolve_dotenv_path", lambda: env_path)
    monkeypatch.setattr(main_module, "current_workspace_id", lambda request: workspace_id)
    monkeypatch.setattr(main_module, "_activate_runtime_reload", lambda *args: pytest.fail("failed save cannot activate"))
    workspace_settings.save_workspace_secret(workspace_id, "llm_api_key", "synthetic-before")
    security = workspace_settings._run_security
    def refuse_restore(arguments, *, command_input=None):
        command = security_command(arguments, command_input)
        if command[0] == "add-generic-password" and command[command.index("-w") + 1] == "synthetic-before":
            return subprocess.CompletedProcess(arguments, 36, "", "synthetic restore denied")
        return security(arguments, command_input=command_input)
    monkeypatch.setattr(workspace_settings, "_run_security", refuse_restore)
    replace = env_files.os.replace
    def refuse_device(source, target):
        if Path(target) == env_path:
            raise PermissionError("synthetic device target denied")
        return replace(source, target)
    monkeypatch.setattr(env_files.os, "replace", refuse_device)
    response = TestClient(main_module.app, client=("127.0.0.1", 50000)).post("/api/settings/runtime", json={
        "llm_api_key": "synthetic-after", "llm_model": "synthetic-new-model", "draft_background_music_path": "/tmp/synthetic-bgm.wav"})
    assert response.status_code == 503 and "恢复未完成" in response.text
    assert "synthetic-before" not in response.text and "synthetic-after" not in response.text
    assert workspace_settings.read_workspace_secret_fresh(workspace_id, "llm_api_key") == "synthetic-after"
    assert not env_path.exists()


@pytest.mark.parametrize("recover_by", ["replace", "delete"])
def test_failed_connection_rollback_blocks_use_after_reopen_and_supports_explicit_recovery(
        tmp_path, monkeypatch, workspace_secrets_tool_double, recover_by):
    import subprocess
    from app import runtime_settings as runtime
    from app import workspace_settings as workspace
    from workspace_secret_test_fixtures import security_command

    workspace_id = "connection-recovery"
    env_path = tmp_path / "device.env"
    original_url, new_url = "https://original.invalid/v1", "https://new.invalid/v1"
    monkeypatch.setattr(main_module, "runtime_env_path", env_path)
    monkeypatch.setattr(env_files, "_resolve_dotenv_path", lambda: env_path)
    monkeypatch.setattr(main_module, "current_workspace_id", lambda _: workspace_id)
    workspace.save_workspace_config(workspace_id, {
        "llm_provider": "minimax", "llm_api_key_provider": "minimax", "llm_base_url": original_url,
    })
    workspace.save_workspace_secret(workspace_id, "llm_api_key", "synthetic-original")
    workspace.save_workspace_secret(workspace_id, "deepseek_api_key", "synthetic-other-provider")
    client = TestClient(main_module.app, client=("127.0.0.1", 50000))
    path = "/api/settings/runtime"
    original_revision = client.get(path).json()["connection_revision"]
    backend = workspace._run_security

    def refuse_original_secret(args, *, command_input=None):
        command = security_command(args, command_input)
        if command[0] == "add-generic-password" and command[command.index("-w") + 1] == "synthetic-original":
            return subprocess.CompletedProcess(args, 36, "", "synthetic restore refused")
        return backend(args, command_input=command_input)

    def refuse_config_commit(_):
        assert workspace.pending_workspace_credential_recovery(workspace_id) == {"llm_api_key"}
        raise PermissionError("synthetic config replacement refused")

    with monkeypatch.context() as failure:
        failure.setattr(runtime, "commit_prepared_workspace_config", refuse_config_commit)
        failure.setattr(workspace, "_run_security", refuse_original_secret)
        result = client.post(path, json={
            "llm_provider": "minimax", "llm_base_url": new_url,
            "llm_api_key": "synthetic-unsettled", "expected_connection_revision": original_revision,
        })
    assert result.status_code == 503
    assert result.json()["detail"]["error"] == "llm_connection_recovery_required"
    assert "synthetic-unsettled" not in result.text
    assert workspace.load_workspace_config(workspace_id)["llm_base_url"] == original_url
    assert workspace.read_workspace_secret_fresh(workspace_id, "llm_api_key") == "synthetic-unsettled"

    with workspace._lock:
        workspace._secret_cache.clear()
        workspace._secret_observations.clear()
    reopened = TestClient(main_module.app, client=("127.0.0.1", 50000))
    with monkeypatch.context() as no_key_reads:
        no_key_reads.setattr(workspace, "_run_security", lambda *args, **kwargs: pytest.fail("unsettled key accessed"))
        with pytest.raises(workspace.WorkspaceCredentialRecoveryRequired):
            main_module._workspace_settings_for(workspace_id)
        view = reopened.get(path).json()
    assert view["connection_recovery_required"] is True
    assert view["connection_revision"] != original_revision
    assert view["status"]["llm"]["configured"] is False
    assert {item["name"]: item["value"] for item in view["settings"]}["LLM_SERVICE_CAUSE"] == "llm_connection_recovery_required"

    refused = reopened.post(path, json={"llm_model": "new-label", "expected_connection_revision": view["connection_revision"]})
    assert refused.status_code == 409
    assert refused.json()["detail"]["error"] == "llm_connection_recovery_required"

    update = ({"llm_provider": "minimax", "llm_base_url": new_url, "llm_api_key": "synthetic-recovered"}
              if recover_by == "replace" else {"llm_key_action": "delete"})
    recovered = reopened.post(path, json={**update, "expected_connection_revision": view["connection_revision"]})
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["connection_recovery_required"] is False
    assert not workspace.pending_workspace_credential_recovery(workspace_id)
    settings = main_module._workspace_settings_for(workspace_id)
    if recover_by == "replace":
        assert (settings.effective_llm_base_url, settings.effective_llm_api_key) == (new_url, "synthetic-recovered")
    else:
        assert (settings.effective_llm_base_url, settings.effective_llm_api_key) == (original_url, None)
    assert workspace.read_workspace_secret_fresh(workspace_id, "deepseek_api_key") == "synthetic-other-provider"


def test_runtime_settings_activation_failure_reports_persistence_completed(tmp_path, monkeypatch):
    env_path = tmp_path / "device.env"
    monkeypatch.setattr(main_module, "runtime_env_path", env_path)
    monkeypatch.setattr(env_files, "_resolve_dotenv_path", lambda: env_path)
    def activation_refusal(*args):
        raise RuntimeError("synthetic activation-call refusal")
    monkeypatch.setattr(main_module, "_activate_runtime_reload", activation_refusal)
    response = TestClient(main_module.app, client=("127.0.0.1", 50000)).post("/api/settings/runtime",
        json={"draft_background_music_path": "/tmp/synthetic-saved-bgm.wav"})
    assert response.status_code == 503 and "配置已保存，运行重载失败" in response.text
    assert "DRAFT_BACKGROUND_MUSIC_PATH=/tmp/synthetic-saved-bgm.wav" in env_path.read_text()


def test_runtime_settings_bgm_path_rejected_for_non_local_client(tmp_path, monkeypatch):
    """POST /api/settings/runtime rejects non-local client even with BGM path."""
    env_path = tmp_path / ".env"
    monkeypatch.setattr(main_module, "runtime_env_path", env_path)

    remote_client = TestClient(
        main_module.app,
        client=("203.0.113.10", 50000),
    )
    response = remote_client.post(
        "/api/settings/runtime",
        json={"draft_background_music_path": "/tmp/should_not_persist.mp3"},
    )
    assert response.status_code == 403
    assert not env_path.exists()



def test_conversation_dependencies_do_not_disable_direct_model_features(tmp_path, monkeypatch):
    from app.assistant_pi import pi_runtime_checks
    from app.config import Settings
    from app.runtime_health import runtime_health
    monkeypatch.setenv("AI_VIDEO_DIARY_PI_EXECUTABLE", str(tmp_path / "missing-pi"))
    monkeypatch.setattr("app.assistant_pi.shutil.which", lambda *args, **kwargs: None)
    settings = Settings(llm_api_key="isolated-synthetic-key", llm_api_key_provider="minimax",
                        model_root_path=str(tmp_path / "models"))
    health = runtime_health(settings)
    items = {x["id"]: x for x in health["items"]}
    gates = {x["feature"]: x for x in health["feature_gates"]}
    assert items["pi"]["status"] == "missing"
    assert items["pi_node"]["status"] == "missing"
    assert not gates["assistant-conversation"]["available"]
    assert "密钥" in items["pi"]["reason"] and "不是" in items["pi"]["reason"]
    assert gates["generate-topics"]["available"]
    assert gates["generate-script"]["available"]
    assert "isolated-synthetic-key" not in str(health)
    assert pi_runtime_checks()[0]["fix_command"] == "npm install -g @earendil-works/pi-coding-agent@1.10.0"


def test_dedicated_deepseek_credential_precedes_unbound_legacy_key():
    from dataclasses import replace
    from app.config import Settings
    settings = Settings(llm_provider="deepseek", llm_api_key="legacy", deepseek_api_key="dedicated")
    assert settings.effective_llm_api_key == "dedicated"
    assert replace(settings, llm_api_key_provider="deepseek").effective_llm_api_key == "legacy"
    assert replace(settings, llm_api_key_provider="minimax").effective_llm_api_key == "dedicated"
