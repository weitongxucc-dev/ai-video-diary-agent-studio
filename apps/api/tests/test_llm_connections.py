from concurrent.futures import ThreadPoolExecutor
from functools import partial
from inspect import signature
from pathlib import Path
from threading import Event

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import llm_connections as connections
from app import workspace_settings as storage
from app.config import Settings
from app.runtime_settings_routes import build_runtime_settings_router
from app.schemas import TaskLlmConnectionSelection


@pytest.fixture
def settings_client():
    app = FastAPI()

    def require_connection_access(request, workspace_id):
        if request.headers.get("x-test-role") == "member" or getattr(app.state, "connection_denied", False):
            raise HTTPException(403, "当前成员尚未获得此文字服务的使用权限。")

    parameters = dict.fromkeys(signature(build_runtime_settings_router).parameters)
    parameters.update(
        route_names=("get_llm_connections", "update_llm_connections", "list_llm_connection_models"),
        workspace_for=lambda: lambda request: request.headers.get("x-test-workspace", "test-owner"),
        local_host_for=lambda: lambda host: host == "127.0.0.1",
        llm_connection_access=require_connection_access,
    )
    app.include_router(build_runtime_settings_router(**parameters))
    return TestClient(app, client=("127.0.0.1", 50000))


PATH = "/api/settings/llm-connections"


def _save(client, provider, api_key, *, revision=None, **overrides):
    return client.post(PATH, json={
        "provider": provider, "action": "save", "api_key": api_key, "expected_revision": revision, **overrides,
    })


def test_default_selection_requires_provider_and_accepts_optional_level_without_changing_extra_shape():
    extra = {"connection_id": "deepseek", "model": "deepseek-flash", "revision": "a" * 64}
    assert TaskLlmConnectionSelection.model_validate(extra).model_dump(exclude_none=True) == extra
    default = {**extra, "connection_id": "default", "provider": "deepseek"}
    assert TaskLlmConnectionSelection.model_validate(default).model_dump(exclude_none=True) == default
    for level in ("low", "off"):
        explicit = {**default, "thinking_level": level}
        assert TaskLlmConnectionSelection.model_validate(explicit).model_dump(exclude_none=True) == explicit
    with pytest.raises(ValidationError):
        TaskLlmConnectionSelection.model_validate({key: value for key, value in default.items() if key != "provider"})
    for provider in ("deepseek", None):
        with pytest.raises(ValidationError):
            TaskLlmConnectionSelection.model_validate({**extra, "provider": provider})


def test_default_thinking_selection_checks_exact_binding_before_reading_a_cold_key(
    workspace_secrets_tool_double, monkeypatch,
):
    workspace = "test-default"
    storage.save_workspace_config(workspace, {"llm_provider": "deepseek", "llm_model": "deepseek-flash"})
    storage.save_workspace_secret(workspace, "llm_api_key", "synthetic-default")
    revision = storage.workspace_connection_revision(workspace)
    selected = {"connection_id": "default", "revision": revision, "provider": "deepseek",
                "model": "deepseek-flash", "thinking_level": "low"}
    reads = []
    run = workspace_secrets_tool_double.run

    def track(arguments, **options):
        reads.append(arguments)
        return run(arguments, **options)

    monkeypatch.setattr(storage, "_run_security", track)
    with storage._lock:
        storage._secret_cache.clear()
        storage._secret_observations.clear()
    base = Settings(llm_thinking_level="medium")
    assert storage.observed_workspace_settings(workspace, base).effective_llm_api_key_status == "unknown"
    for changes, code in (
        ({"revision": "0" * 64}, "llm_connection_changed"),
        ({"provider": "minimax"}, "llm_connection_changed"),
        ({"model": "deepseek-v4-pro"}, "llm_connection_changed"),
        ({"thinking_level": "minimal"}, "llm_connection_thinking_unsupported"),
    ):
        with pytest.raises(connections.LlmConnectionSelectionError) as error:
            connections.resolve_llm_connection(workspace, {**selected, **changes}, base)
        assert error.value.code == code
    assert not reads
    resolved = connections.resolve_llm_connection(workspace, selected, base)
    assert (resolved.effective_llm_provider, resolved.effective_llm_model) == ("deepseek", "deepseek-flash")
    assert resolved.llm_connection_origin == "default"
    assert resolved.llm_thinking_level == "low"
    assert resolved.effective_llm_api_key == "synthetic-default"
    assert reads
    assert storage.workspace_connection_revision(workspace) == revision
    assert storage.workspace_settings(workspace, base).settings.llm_thinking_level == base.llm_thinking_level
    inherited = connections.resolve_llm_connection(
        workspace, {key: value for key, value in selected.items() if key != "thinking_level"}, base,
    )
    assert inherited.llm_thinking_level == "medium"
    assert inherited.llm_connection_origin == "default"
    storage.save_workspace_config(workspace, {"llm_base_url": "https://synthetic.invalid/v1"})
    selected["revision"] = storage.workspace_connection_revision(workspace)
    with pytest.raises(connections.LlmConnectionSelectionError) as error:
        connections.resolve_llm_connection(workspace, selected, base)
    assert error.value.code == "llm_connection_thinking_unsupported"


def test_saved_connections_do_not_replace_the_workspace_default_or_each_others_keys(
    settings_client, workspace_secrets_tool_double, monkeypatch,
):
    workspace_id = "test-owner"
    storage.save_workspace_config(workspace_id, {"llm_provider": "minimax", "llm_model": "existing-default"})
    storage.save_workspace_secret(workspace_id, "llm_api_key", "synthetic-default")
    default_revision = storage.workspace_connection_revision(workspace_id)
    first = _save(settings_client, "deepseek", "synthetic-deepseek")
    assert first.status_code == 200
    deepseek, = first.json()["items"]
    assert (deepseek["model"], deepseek["configured"]) == ("deepseek-flash", True)
    second = _save(settings_client, "minimax", "synthetic-minimax")
    assert second.status_code == 200
    minimax, = [row for row in second.json()["items"] if row["connection_id"] == "minimax"]
    assert "synthetic" not in second.text

    slot_path = storage.workspace_config_path(workspace_id).with_name("llm-extra-deepseek.json")
    legacy_config = slot_path.read_bytes()
    assert b"additional_models" not in legacy_config
    reads = []
    run = workspace_secrets_tool_double.run

    def track(arguments, **options):
        reads.append(arguments)
        return run(arguments, **options)

    monkeypatch.setattr(storage, "_run_security", track)
    with storage._lock:
        storage._secret_cache.clear()
        storage._secret_observations.clear()
    cold = settings_client.get(PATH)
    assert cold.status_code == 200
    assert all(row["configured"] is None for row in cold.json()["items"])
    assert cold.json()["items"][0]["revision"] == deepseek["revision"]
    assert slot_path.read_bytes() == legacy_config
    assert not reads
    assert settings_client.get(PATH, headers={"x-test-workspace": "test-other"}).json() == {"items": []}
    member = {"x-test-role": "member"}
    assert settings_client.get(PATH, headers=member).status_code == 403
    assert settings_client.post(PATH, headers=member, json={
        "provider": "deepseek", "action": "delete", "expected_revision": deepseek["revision"],
    }).status_code == 403
    with pytest.raises(connections.LlmConnectionSelectionError) as other:
        connections.resolve_llm_connection("test-other", deepseek, Settings())
    assert other.value.code == "llm_connection_changed"
    assert not reads

    for chosen, wanted_key in ((deepseek, "synthetic-deepseek"), (minimax, "synthetic-minimax")):
        result = connections.resolve_llm_connection(workspace_id, chosen, Settings(llm_api_key="other-base-key"))
        assert result.llm_connection_origin == "extra"
        assert (result.effective_llm_provider, result.effective_llm_model, result.effective_llm_api_key) == (
            chosen["provider"], chosen["model"], wanted_key,
        )
    assert [request[request.index("-s") + 1] for request in reads] == [
        storage._service_name(workspace_id, storage.EXTRA_LLM_SECRET_FIELDS[provider])
        for provider in ("deepseek", "minimax")
    ]
    assert storage.workspace_connection_revision(workspace_id) == default_revision
    default_settings = storage.workspace_settings(workspace_id).settings
    assert default_settings.effective_llm_api_key == "synthetic-default"
    assert default_settings.llm_connection_origin == "default"
    assert Settings().llm_connection_origin is None

    removed = settings_client.post(PATH, json={
        "provider": "deepseek", "action": "delete", "expected_revision": deepseek["revision"],
    })
    assert removed.status_code == 200
    assert removed.json()["items"] == [minimax]
    assert storage.workspace_connection_revision(workspace_id) == default_revision


def test_list_does_not_pair_an_old_revision_with_a_concurrent_new_model(
    settings_client, workspace_secrets_tool_double, monkeypatch,
):
    before, = _save(settings_client, "deepseek", "synthetic-key").json()["items"]
    read_revision = Event()
    save_finished = Event()
    revision = connections.workspace_config_revision

    def pause_after_revision(*args):
        value = revision(*args)
        if not read_revision.is_set():
            read_revision.set()
            assert save_finished.wait(timeout=5)
        return value

    monkeypatch.setattr(connections, "workspace_config_revision", pause_after_revision)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with storage.workspace_connection_lock("test-owner"):
            reading = pool.submit(settings_client.get, PATH)
            try:
                assert read_revision.wait(timeout=5)
                saved, = connections.update_llm_connection(
                    "test-owner", "deepseek", model="replacement-model", base_url=None,
                    api_key=None, expected_revision=before["revision"], action="save",
                )
            finally:
                save_finished.set()
        response = reading.result(timeout=5)

    assert response.status_code == 503
    assert saved["revision"] != before["revision"]
    assert settings_client.get(PATH).json()["items"] == [saved]


def test_requires_current_revision_and_saved_model_with_no_fallback(settings_client, workspace_secrets_tool_double):
    first = _save(settings_client, "deepseek", "synthetic-first").json()["items"][0]
    assert _save(settings_client, "deepseek", "synthetic-wrong").status_code == 409
    assert _save(settings_client, "deepseek", "synthetic-wrong", revision=first["revision"],
                 base_url="https://another-service.invalid/v1").status_code == 422
    updated = _save(settings_client, "deepseek", None, revision=first["revision"], model="deepseek-v4-pro")
    assert updated.status_code == 200
    current, = updated.json()["items"]
    assert first["revision"] != current["revision"]
    assert current["model"] == "deepseek-v4-pro"
    for stale in (first, {**current, "model": "deepseek-flash"}):
        with pytest.raises(connections.LlmConnectionSelectionError) as error:
            connections.resolve_llm_connection("test-owner", stale, Settings())
        assert error.value.code == "llm_connection_changed"
    assert connections.resolve_llm_connection("test-owner", current, Settings()).effective_llm_api_key == "synthetic-first"

    workspace_secrets_tool_double.locked = True
    with pytest.raises(connections.LlmConnectionSelectionError) as locked:
        connections.resolve_llm_connection("test-owner", current, Settings())
    assert locked.value.code == "llm_connection_unavailable"
    assert settings_client.get(PATH).json()["items"][0]["configured"] is None
    invalid = settings_client.post(PATH, json={"provider": "deepseek", "action": "save", "api_key": "synthetic-private"})
    assert invalid.status_code == 422
    assert "synthetic-private" not in invalid.text


def test_interrupted_optional_key_recovery_is_scoped_and_requires_a_deliberate_repair(
    settings_client, workspace_secrets_tool_double, monkeypatch,
):
    storage.save_workspace_config("test-owner", {"llm_provider": "minimax"})
    storage.save_workspace_secret("test-owner", "llm_api_key", "synthetic-original-default")
    first = _save(settings_client, "deepseek", "synthetic-original-extra").json()["items"][0]
    minimax = _save(settings_client, "minimax", "synthetic-minimax").json()["items"][1]
    with monkeypatch.context() as broken:
        def cannot_publish(*_args):
            raise OSError("fixture config publication interrupted")

        def cannot_restore(*_args):
            raise storage.WorkspaceSecretStoreError("fixture credential restoration interrupted")

        broken.setattr(connections, "commit_prepared_workspace_config", cannot_publish)
        broken.setattr(connections, "restore_prepared_workspace_secrets", cannot_restore)
        failed = _save(settings_client, "deepseek", "synthetic-unsettled", revision=first["revision"])
        assert failed.status_code == 503
        assert "synthetic-unsettled" not in failed.text

    pending = settings_client.get(PATH).json()["items"][0]
    assert pending["revision"] != first["revision"]
    assert pending["configured"] is None
    assert not storage.pending_workspace_credential_recovery("test-owner")
    with pytest.raises(connections.LlmConnectionSelectionError) as error:
        connections.resolve_llm_connection("test-owner", pending, Settings())
    assert error.value.code == "llm_connection_recovery_required"
    assert _save(settings_client, "deepseek", None, revision=pending["revision"]).status_code == 409
    assert connections.resolve_llm_connection("test-owner", minimax, Settings()).effective_llm_api_key == "synthetic-minimax"
    assert storage.workspace_settings("test-owner").settings.effective_llm_api_key == "synthetic-original-default"

    healed = _save(settings_client, "deepseek", "synthetic-repair", revision=pending["revision"])
    assert healed.status_code == 200
    assert connections.resolve_llm_connection("test-owner", healed.json()["items"][0], Settings()).effective_llm_api_key == "synthetic-repair"



def _catalog_selection(connection):
    return {key: connection[key] for key in ("connection_id", "revision", "model")}


@pytest.fixture
def use_model_directory(monkeypatch):
    def configure(handler):
        monkeypatch.setattr(
            connections, "_fetch_model_directory",
            partial(connections._fetch_model_directory, transport=httpx.MockTransport(handler)),
        )
    return configure


@pytest.mark.parametrize(("provider", "provider_url", "ids"), [
    ("deepseek", "https://api.deepseek.com/models", ["deepseek-flash", "deepseek-v4-pro"]),
    ("minimax", "https://api.minimax.cn/v1/models", ["MiniMax-M4", "MiniMax-M3"]),
])
def test_reads_only_the_official_model_directory_for_its_saved_connection(
    settings_client, use_model_directory, provider, provider_url, ids,
):
    key = "synthetic-directory-key"
    saved = _save(settings_client, provider, key).json()["items"][0]
    calls = []

    def get_models(request):
        calls.append(request)
        assert request.method == "GET"
        assert str(request.url) == provider_url
        assert request.headers["authorization"] == f"Bearer {key}"
        assert not request.content
        return httpx.Response(200, json={
            "object": "list", "data": [{"id": model, "unknown": "private-provider-data"} for model in [*ids, ids[0]]],
        })

    use_model_directory(get_models)
    response = settings_client.post(PATH + "/models", json=_catalog_selection(saved))
    assert response.status_code == 200
    assert response.json() == {"models": ids, "connection_id": provider, "revision": saved["revision"]}
    assert len(calls) == 1
    assert settings_client.get(PATH).json()["items"] == [saved]
    assert saved["thinking_levels"] == (["off", "low", "high", "max"] if provider == "deepseek" else [])


@pytest.mark.parametrize(("provider_reply", "error"), [
    ("redirect", "llm_model_directory_unavailable"),
    ("timeout", "llm_model_directory_unavailable"),
    ("truncated", "llm_model_directory_unavailable"),
    ("rejected", "llm_model_directory_key_rejected"),
])
def test_model_directory_failure_preserves_the_saved_configuration_and_hides_provider_data(
    settings_client, use_model_directory, provider_reply, error,
):
    saved = _save(settings_client, "deepseek", "synthetic-directory-key").json()["items"][0]
    calls = []

    def get_models(request):
        calls.append(str(request.url))
        if provider_reply == "redirect":
            return httpx.Response(307, headers={"Location": "https://other.invalid/catalog"})
        if provider_reply == "timeout":
            raise httpx.ReadTimeout("private-provider-data", request=request)
        if provider_reply == "truncated":
            return httpx.Response(200, content=b'{"object":"list","data":[{"id":"private-provider-data"')
        return httpx.Response(403, json={"message": "private-provider-data"})

    use_model_directory(get_models)
    response = settings_client.post(PATH + "/models", json=_catalog_selection(saved))
    assert response.status_code == 502
    assert response.json()["detail"]["error"] == error
    assert "private-provider-data" not in response.text and "synthetic-directory-key" not in response.text
    assert calls == ["https://api.deepseek.com/models"]
    assert settings_client.get(PATH).json()["items"] == [saved]


def test_model_directory_denies_stale_or_unauthorized_selections_before_reading_credentials(
    settings_client, monkeypatch, use_model_directory,
):
    saved = _save(settings_client, "deepseek", "synthetic-directory-key").json()["items"][0]
    no_key = _save(settings_client, "minimax", None).json()["items"][1]
    use_model_directory(lambda _: pytest.fail("an ineligible connection must not reach the provider"))
    missing = settings_client.post(PATH + "/models", json=_catalog_selection(no_key))
    assert missing.status_code == 409 and missing.json()["detail"]["error"] == "llm_connection_key_required"
    monkeypatch.setattr(connections, "read_workspace_secret", lambda *_args, **_kwargs: pytest.fail("unexpected key read"))
    assert settings_client.post(PATH + "/models", headers={"x-test-role": "member"}, json=_catalog_selection(saved)).status_code == 403
    assert settings_client.post(PATH + "/models", headers={"x-test-workspace": "other"}, json=_catalog_selection(saved)).status_code == 409
    assert settings_client.post(PATH + "/models", json={**_catalog_selection(saved), "revision": "0" * 64}).status_code == 409
    assert settings_client.post(PATH + "/models", json={**_catalog_selection(saved), "model": "deepseek-v4-pro"}).status_code == 409


@pytest.mark.parametrize("change", ["revision", "permission"])
def test_model_directory_drops_late_results_if_the_original_selection_is_no_longer_usable(
    settings_client, use_model_directory, change,
):
    saved = _save(settings_client, "deepseek", "synthetic-directory-key").json()["items"][0]

    def get_models(_):
        if change == "revision":
            # No provider request should hold the workspace lock.
            assert _save(settings_client, "deepseek", None, revision=saved["revision"], model="deepseek-v4-pro").status_code == 200
        else:
            settings_client.app.state.connection_denied = True
        return httpx.Response(200, json={"object": "list", "data": [{"id": "deepseek-flash"}]})

    use_model_directory(get_models)
    response = settings_client.post(PATH + "/models", json=_catalog_selection(saved))
    assert response.status_code == (409 if change == "revision" else 403)
    assert "models" not in response.json()


def test_official_anthropic_preset_uses_exact_native_model_capabilities(settings_client):
    response = _save(settings_client, 'anthropic', 'synthetic-anthropic', model='claude-opus-5-5',
                     additional_models=['claude-opus-5-6'])
    assert response.status_code == 200
    saved, = response.json()['items']
    assert saved['base_url'] == 'https://api.anthropic.com/v1'
    known, unknown = saved['models']
    assert known['id'] == 'claude-opus-5-5'
    assert known['thinking_levels'] == ['low', 'medium', 'high', 'xhigh', 'max']
    assert unknown == {'id': 'claude-opus-5-6', 'name': None, 'thinking_levels': []}
    selection = {**_catalog_selection(saved), 'thinking_level': 'xhigh'}
    resolved = connections.resolve_llm_connection('test-owner', selection, Settings())
    assert resolved.effective_llm_base_url == saved['base_url']
    assert resolved.effective_llm_model == known['id']
    assert resolved.llm_thinking_level == 'xhigh'
    with pytest.raises(connections.LlmConnectionSelectionError) as refusal:
        connections.resolve_llm_connection('test-owner', {**selection, 'model': unknown['id']}, Settings())
    assert refusal.value.code == 'llm_connection_thinking_unsupported'


def test_catalog_failure_attempts_once_per_list_and_recovers_on_the_next_read(
    settings_client, workspace_secrets_tool_double, monkeypatch, tmp_path,
):
    from app.assistant import pi_model_catalog as catalog

    project_api = Path(__file__).resolve().parents[1]
    packaged_script = project_api / 'agent_runtime' / 'pi-model-catalog.mjs'
    script_dir = tmp_path / 'runtime'
    script_dir.mkdir()
    monkeypatch.setattr(catalog, 'runtime_bundle', lambda _extension: script_dir)
    invocations = []
    run = catalog.subprocess.run

    def count_catalog_load(args, **kwargs):
        if '--input-type=module' in args:
            invocations.append(args)
        return run(args, **kwargs)

    monkeypatch.setattr(catalog.subprocess, 'run', count_catalog_load)
    response = _save(settings_client, 'deepseek', 'synthetic-key', model='deepseek-flash',
                     additional_models=['deepseek-v4-pro'])
    assert response.status_code == 200
    saved, = response.json()['items']
    assert [model['thinking_levels'] for model in saved['models']] == [[], []]
    assert len(invocations) == 1
    with monkeypatch.context() as denied:
        denied.setattr(connections, 'read_workspace_secret', lambda *_a, **_kw: pytest.fail('unexpected credential read'))
        with pytest.raises(connections.LlmConnectionSelectionError) as refusal:
            connections.resolve_llm_connection('test-owner', {
                **_catalog_selection(saved), 'thinking_level': 'max',
            }, Settings())
        assert refusal.value.code == 'llm_connection_thinking_unsupported'
    assert len(invocations) == 2

    (script_dir / packaged_script.name).write_bytes(packaged_script.read_bytes())
    restored, = settings_client.get(PATH).json()['items']
    assert restored['revision'] == saved['revision']
    assert [model['thinking_levels'] for model in restored['models']] == [
        ['off', 'low', 'high', 'max'], ['off', 'high', 'max'],
    ]
    assert len(invocations) == 3
    assert settings_client.get(PATH).json()['items'] == [restored]
    assert len(invocations) == 3


def test_only_the_canonical_deepseek_flash_connection_accepts_explicit_thinking_levels(
    settings_client, monkeypatch,
):
    workspace = "test-owner"
    saved = _save(settings_client, "deepseek", "synthetic-flash-key").json()["items"][0]
    for level in ("off", "low", "high", "max", None):
        resolved = connections.resolve_llm_connection(workspace, {**_catalog_selection(saved), "thinking_level": level},
                                                      Settings(llm_thinking_level="high"))
        assert resolved.llm_thinking_level == level
    with monkeypatch.context() as patch:
        patch.setattr(connections, "read_workspace_secret", lambda *_args, **_kwargs: pytest.fail("unexpected key read"))
        with pytest.raises(connections.LlmConnectionSelectionError) as error:
            connections.resolve_llm_connection(workspace, {**_catalog_selection(saved), "thinking_level": "medium"}, Settings())
        assert error.value.code == "llm_connection_thinking_unsupported"
    other = _save(settings_client, "minimax", "synthetic-minimax-key").json()["items"][1]
    alias = _save(settings_client, "deepseek", None, revision=saved["revision"],
                  model="deepseek-v4-flash").json()["items"][0]
    assert alias["thinking_levels"] == []
    monkeypatch.setattr(connections, "read_workspace_secret", lambda *_args, **_kwargs: pytest.fail("unexpected key read"))
    for connection, level in ((other, "high"), (alias, "low")):
        with pytest.raises(connections.LlmConnectionSelectionError) as error:
            connections.resolve_llm_connection(workspace, {**_catalog_selection(connection), "thinking_level": level}, Settings())
        assert error.value.code == "llm_connection_thinking_unsupported"



def test_one_connection_lists_and_resolves_two_exact_models_with_native_levels(settings_client, workspace_secrets_tool_double):
    response = _save(settings_client, "deepseek", "synthetic-shared-key", model="deepseek-flash",
                     additional_models=["deepseek-v4-pro"])
    assert response.status_code == 200
    saved, = response.json()["items"]
    flash, pro = saved["models"]
    assert flash == {"id": "deepseek-flash", "name": "DeepSeek V4.1 Flash", "thinking_levels": ["off", "low", "high", "max"]}
    assert pro == {"id": "deepseek-v4-pro", "name": "DeepSeek V4 Pro", "thinking_levels": ["off", "high", "max"]}
    choose = {**_catalog_selection(saved), "model": pro["id"], "thinking_level": "max"}
    result = connections.resolve_llm_connection("test-owner", choose, Settings())
    assert (result.effective_llm_model, result.llm_thinking_level, result.effective_llm_api_key) == (
        "deepseek-v4-pro", "max", "synthetic-shared-key")
    for refused, code in (({**choose, "thinking_level": "low"}, "llm_connection_thinking_unsupported"),
                          ({**choose, "model": "not-saved"}, "llm_connection_changed")):
        with pytest.raises(connections.LlmConnectionSelectionError) as error:
            connections.resolve_llm_connection("test-owner", refused, Settings())
        assert error.value.code == code
    assert "synthetic-shared-key" not in response.text


def test_only_host_owned_presets_can_store_additional_credentials(settings_client, workspace_secrets_tool_double, monkeypatch):
    bad = _save(settings_client, "moonshot", "synthetic-never-save", base_url="https://unverified.invalid/v1")
    assert bad.status_code == 422
    assert "synthetic-never-save" not in bad.text
    assert _save(settings_client, "custom", "synthetic-never-save", base_url="https://unverified.invalid/v1").status_code == 422
    assert settings_client.get(PATH).json() == {"items": []}
    assert storage.cached_workspace_secrets("test-owner") == ()
    assert _save(settings_client, "moonshot", "synthetic-implicit-model").status_code == 422
    assert settings_client.get(PATH).json() == {"items": []}
    saved, = _save(settings_client, "moonshot", "synthetic-moonshot", model="configured-kimi").json()["items"]
    assert saved["connection_id"] == saved["provider"] == "moonshot"
    assert saved["base_url"] == "https://api.moonshot.cn/v1"
    workspace = "test-owner"
    assert saved["configured"] is True
    assert storage.cached_workspace_secrets(workspace) == ()
    assert _save(settings_client, "moonshot", "synthetic-stale", model="other-model").status_code == 409
    assert storage.cached_workspace_secrets(workspace) == ()
    selection = _catalog_selection(saved)
    selected = connections.resolve_llm_connection(workspace, selection, Settings())
    assert selected.effective_llm_api_key == "synthetic-moonshot"
    assert storage.cached_workspace_secrets(workspace) == ("synthetic-moonshot",)
    assert storage.cached_workspace_secrets("test-other") == ()
    assert settings_client.get(PATH, headers={"x-test-workspace": "test-other"}).json() == {"items": []}
    with pytest.raises(connections.LlmConnectionSelectionError) as other:
        connections.resolve_llm_connection("test-other", selection, Settings())
    assert other.value.code == "llm_connection_changed"
    assert "synthetic-moonshot" not in settings_client.get(PATH).text

    with monkeypatch.context() as broken:
        def cannot_publish(*_args):
            raise OSError("fixture config publication interrupted")

        broken.setattr(connections, "commit_prepared_workspace_config", cannot_publish)
        failed = _save(settings_client, "moonshot", "synthetic-rolled-back", revision=saved["revision"],
                       model="other-model", additional_models=["second-model"])
        assert failed.status_code == 503
        assert "synthetic-rolled-back" not in failed.text
    assert settings_client.get(PATH).json() == {"items": [saved]}
    assert storage.cached_workspace_secrets(workspace) == ("synthetic-moonshot",)
    assert connections.resolve_llm_connection(workspace, selection, Settings()).effective_llm_api_key == "synthetic-moonshot"

    removed = settings_client.post(PATH, json={"provider": "moonshot", "expected_revision": saved["revision"], "action": "delete"})
    assert removed.status_code == 200
    assert removed.json() == {"items": []}
    assert storage.cached_workspace_secrets(workspace) == ()
    assert storage.read_workspace_secret_fresh(workspace, storage.EXTRA_LLM_SECRET_FIELDS["moonshot"]) is None
    with pytest.raises(connections.LlmConnectionSelectionError) as revoked:
        connections.resolve_llm_connection(workspace, selection, Settings())
    assert revoked.value.code == "llm_connection_changed"


def test_anonymous_local_preserves_the_host_preset_and_does_not_read_a_key(settings_client, workspace_secrets_tool_double, monkeypatch):
    saved, = _save(settings_client, "ollama", None, model="local-actually-installed").json()["items"]
    assert saved["configured"] is True
    assert saved["base_url"] == "http://127.0.0.1:11434/v1"
    monkeypatch.setattr(connections, "read_workspace_secret", lambda *_args, **_kwargs: pytest.fail("unexpected key read"))
    selection = connections.resolve_llm_connection("test-owner", _catalog_selection(saved), Settings(llm_api_key="do-not-reuse"))
    assert selection.llm_allows_anonymous_local
    assert selection.effective_llm_model == "local-actually-installed"
    assert selection.effective_llm_api_key is None
