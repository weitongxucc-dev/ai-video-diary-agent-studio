import json
import os
import subprocess
import sys
import pytest

from app import llm_connections as connections
from app import runtime_settings as runtime
from app import workspace_settings as storage
from app.config import Settings

READ_ONLY_ROOT = "AI_VIDEO_DIARY_READ_ONLY_WORKSPACE_CONFIG_ROOT"
WORKSPACE = "local"
EXTRA = "minimax"
EXTRA_FIELD = "extra_llm_minimax_api_key"


@pytest.fixture
def shared(tmp_path, monkeypatch, workspace_secrets_tool_double):
    source_root = storage.workspace_config_root()
    base = Settings()
    runtime.apply_workspace_runtime_settings_update(WORKSPACE, {
        "llm_provider": "deepseek", "llm_base_url": "https://api.deepseek.com",
        "llm_model": "deepseek-flash", "llm_api_key": "synthetic-default",
    }, lambda: None)
    connections.update_llm_connection(WORKSPACE, EXTRA, model="MiniMax-M3", base_url=None,
                                      api_key="synthetic-extra", expected_revision=None, action="save")
    default_path = storage.workspace_config_path(WORKSPACE)
    extra_path = default_path.with_name(f"llm-extra-{EXTRA}.json")
    assert storage.workspace_settings(WORKSPACE, base).settings.effective_llm_api_key == "synthetic-default"
    store = tmp_path / "isolated-store"
    store.touch()
    monkeypatch.setenv("AI_VIDEO_DIARY_KEYCHAIN_PATH", str(store))
    monkeypatch.setenv(READ_ONLY_ROOT, str(source_root))
    # A distinct writable runtime root must never be used as fallback for the shared model config.
    monkeypatch.setenv("AI_VIDEO_DIARY_WORKSPACE_CONFIG_ROOT", str(tmp_path / "other-config"))
    return base, default_path, extra_path, workspace_secrets_tool_double


def test_trial_cannot_write_shared_connections_but_can_save_device_settings(shared, tmp_path, monkeypatch):
    _, default, extra, tool = shared
    original_secrets = dict(tool.items)
    original_files = {path.name: path.read_bytes() for path in default.parent.iterdir()}
    runtime_path = tmp_path / "device-settings"
    assert runtime.apply_runtime_settings_save(WORKSPACE, runtime_path, {
        "local_whisper_language": "zh",
    })
    assert "LOCAL_WHISPER_LANGUAGE=zh" in runtime_path.read_text()
    for unsafe in (
        lambda: runtime.apply_runtime_settings_save(WORKSPACE, runtime_path, {"llm_key_action": "delete"}),
        lambda: runtime.apply_runtime_settings_save(WORKSPACE, runtime_path, {"llm_api_key": "synthetic-replacement"}),
        lambda: connections.update_llm_connection(WORKSPACE, EXTRA, model=None, base_url=None,
                                                  api_key=None, expected_revision=None, action="delete"),
        lambda: storage.save_workspace_config(WORKSPACE, {"llm_model": "synthetic-other"}),
        lambda: storage.save_workspace_secret(WORKSPACE, "llm_api_key", "synthetic-other"),
        lambda: storage.delete_workspace_secret(WORKSPACE, EXTRA_FIELD),
        lambda: storage.record_workspace_credential_recovery(WORKSPACE, frozenset({"llm_api_key"})),
        lambda: storage.record_credential_recovery(extra.with_suffix(".recovery.json"), extra, frozenset()),
        lambda: runtime.apply_runtime_settings_update(runtime_path, {"llm_model": "synthetic-other"}, lambda: None),
    ):
        with pytest.raises(storage.WorkspaceSecretStoreError):
            unsafe()
    assert tool.items == original_secrets
    assert {path.name: path.read_bytes() for path in default.parent.iterdir()} == original_files
    monkeypatch.delenv(READ_ONLY_ROOT)
    monkeypatch.setenv("AI_VIDEO_DIARY_WORKSPACE_CONFIG_ROOT", str(default.parent.parent))
    assert runtime.apply_workspace_runtime_settings_update(WORKSPACE, {"llm_model": "synthetic-normal"}, lambda: None)
    assert storage.load_workspace_config(WORKSPACE)["llm_model"] == "synthetic-normal"


def test_trial_authorized_read_is_fresh_and_observations_never_read_credentials(shared, monkeypatch):
    base, default, _, tool = shared
    calls = []

    def track(arguments, **options):
        calls.append(arguments[0])
        assert arguments[-1] == os.environ["AI_VIDEO_DIARY_KEYCHAIN_PATH"]
        return tool.run(arguments, **options)

    monkeypatch.setattr(storage, "_run_security", track)
    assert storage.observed_workspace_settings(WORKSPACE, base).effective_llm_api_key_status == "unknown"
    extra, = connections.list_llm_connections(WORKSPACE)
    assert extra["configured"] is None
    assert not calls
    assert storage.workspace_config_path(WORKSPACE) == default
    generic = (WORKSPACE, storage._service_name(WORKSPACE, "llm_api_key"))
    tool.items[generic] = "synthetic-rotated"
    selected = {"connection_id": "default", "provider": "deepseek", "model": "deepseek-flash", "thinking_level": "low",
                "revision": storage.workspace_connection_revision(WORKSPACE)}
    resolved = connections.resolve_llm_connection(WORKSPACE, selected, base)
    assert resolved.effective_llm_api_key == "synthetic-rotated"
    more = connections.resolve_llm_connection(WORKSPACE, extra, base)
    assert more.effective_llm_api_key == "synthetic-extra"
    reads = len(calls)
    assert reads and set(calls) == {"find-generic-password"}
    observed = storage.observed_workspace_settings(WORKSPACE, base)
    assert observed.effective_llm_api_key is None and observed.llm_configured
    assert connections.list_llm_connections(WORKSPACE)[0]["configured"] is True
    assert len(calls) == reads
    tool.items.pop(generic)
    assert storage.workspace_settings(WORKSPACE, base).settings.effective_llm_api_key is None
    assert not storage.observed_workspace_settings(WORKSPACE, base).llm_configured
    with pytest.raises(storage.WorkspaceSecretStoreError):
        storage.workspace_settings("test-other", base)
    with pytest.raises(storage.WorkspaceSecretStoreError):
        storage.workspace_settings(WORKSPACE, Settings(supabase_url="https://synthetic.invalid", supabase_publishable_key="synthetic"))
    monkeypatch.delenv("AI_VIDEO_DIARY_KEYCHAIN_PATH")
    with pytest.raises(storage.WorkspaceSecretStoreError):
        storage.workspace_settings(WORKSPACE, base)


@pytest.mark.parametrize("slot", ["implicit-default", "extra"])
def test_trial_rejects_a_read_spanning_another_processs_recovery_window(shared, monkeypatch, slot):
    base, default, extra, tool = shared
    published, = connections.list_llm_connections(WORKSPACE)
    marker = (default.with_name("llm-credential-recovery.json") if slot == "implicit-default"
              else extra.with_suffix(".recovery.json"))
    changed = False

    def during_read(arguments, **options):
        nonlocal changed
        if not changed:
            changed = True
            subprocess.run([sys.executable, "-I", "-c", """
from pathlib import Path
import sys
marker = Path(sys.argv[1])
marker.write_text('["synthetic"]')
marker.unlink()
""", str(marker)], check=True)
        return tool.run(arguments, **options)

    monkeypatch.setattr(storage, "_run_security", during_read)
    if slot == "implicit-default":
        with pytest.raises(storage.WorkspaceSecretStoreError):
            storage.workspace_settings(WORKSPACE, base)
        assert storage.observed_workspace_settings(WORKSPACE, base).effective_llm_api_key_status == "unknown"
    else:
        with pytest.raises(connections.LlmConnectionSelectionError):
            connections.resolve_llm_connection(WORKSPACE, published, base)
        assert connections.list_llm_connections(WORKSPACE)[0]["configured"] is None
    assert changed and not marker.exists()


@pytest.mark.parametrize("missing", [None, "llm_provider", "llm_base_url", "llm_model"])
def test_trial_incomplete_default_never_reads_a_key(shared, monkeypatch, missing):
    base, config, _, _ = shared
    # Simulate the original process removing the file or a required field.
    if missing is None:
        config.unlink()
    else:
        fields = json.loads(config.read_text())
        fields.pop(missing)
        config.write_text(json.dumps(fields))

    def unexpected_read(*args, **kwargs):
        pytest.fail("Incomplete default configuration must be rejected before touching the credential store")

    monkeypatch.setattr(storage, "_run_security", unexpected_read)
    observed = storage.observed_workspace_settings(WORKSPACE, base)
    assert not observed.llm_configured
    with pytest.raises(storage.WorkspaceSecretStoreError):
        storage.workspace_settings(WORKSPACE, base)
    with pytest.raises(connections.LlmConnectionSelectionError):
        connections.resolve_llm_connection(WORKSPACE, {
            "connection_id": "default", "provider": "deepseek", "model": "deepseek-flash", "thinking_level": "low",
            "revision": storage.workspace_connection_revision(WORKSPACE),
        }, base)
