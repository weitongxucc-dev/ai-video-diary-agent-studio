import json
import shutil
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from app.materials.library_routes import MaterialLibraryHTTPAdapter
from fastapi.testclient import TestClient
from types import SimpleNamespace
from uuid import uuid4

import app.assistant_capability_routes as capability_routes
import app.main as main_module
from app.assistant_pi import ASSISTANT_BUSINESS_TOOLS, AssistantUnavailable
from app.conversation_repository import ConversationRepository
from app.editing_resource_catalog import packaged_skill_resources
from app.local_members import LocalMemberService


@pytest.fixture(autouse=True)
def assistant_capability_metadata_guard(request, monkeypatch, tmp_path):
    if request.node.originalname != 'test_assistant_capabilities_describes_product_sdk_runtime':
        return None
    import sqlite3
    import subprocess
    import wave
    import httpx
    from PIL import Image
    from app import assistant_pi
    from app.assistant import runtime_checks
    from app.auth import SupabaseAuthContext
    from app.config import Settings
    from app.device_runtime import DeviceRuntime
    from app.device_scheduler import DeviceScheduler

    violations = []

    def forbidden(*args, **kwargs):
        violations.append('actual-pi-runtime-or-media')
        pytest.fail('controlled capability projection forbids actual Pi checks, network, runtime and media')

    # Protect before the original member seed; the original body later supplies its controlled main lambda.
    monkeypatch.setattr(subprocess, 'Popen', forbidden)
    monkeypatch.setattr(wave, 'open', forbidden)
    monkeypatch.setattr(Image, 'open', forbidden)
    monkeypatch.setattr(Image, 'new', forbidden)
    monkeypatch.setattr(Image.Image, 'save', forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, 'handle_request', forbidden)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, 'handle_async_request', forbidden)
    monkeypatch.setattr(assistant_pi, 'pi_runtime_checks', forbidden)
    monkeypatch.setattr(assistant_pi, 'runtime_checks', forbidden)
    monkeypatch.setattr(runtime_checks, 'runtime_checks', forbidden)
    monkeypatch.setattr(main_module, 'pi_runtime_checks', forbidden)
    for name in ('start', 'run_once', 'wake'):
        monkeypatch.setattr(DeviceRuntime, name, forbidden)
    monkeypatch.setattr(DeviceScheduler, 'pick_and_grant', forbidden)
    for name in ('_creation_runtime', '_build_device_components', '_start_device_runtime',
                 '_device_operation_budget', '_workspace_settings_for', 'run_task_turn',
                 'run_plan_turn', 'start_assistant_continuation_driver'):
        monkeypatch.setattr(main_module, name, forbidden)
    monkeypatch.setattr(main_module, 'montage_renderer', SimpleNamespace(render=forbidden))
    monkeypatch.setattr(main_module, 'narration_generator', SimpleNamespace(generate_for_creation_task=forbidden))
    settings = Settings(database_path=str(tmp_path / 'unused.sqlite'),
        video_inbox_path=str(tmp_path / 'library'), video_output_path=str(tmp_path / 'outputs'),
        model_root_path=str(tmp_path / 'models'), temporary_root_path=str(tmp_path / 'temporary'),
        draft_output_path=str(tmp_path / 'drafts'), jianying_draft_root_path=str(tmp_path / 'jianying'),
        obsidian_vault_path=None, hermes_radar_path=None, local_whisper_python_path=None,
        local_whisper_cli_path=None, local_whisper_model_path=None, model_runtime_python_path=None,
        native_portrait_worker_path=None, supabase_url=None, supabase_publishable_key=None)
    monkeypatch.setattr(main_module, 'settings', settings)
    monkeypatch.setattr(main_module, 'auth_context', SupabaseAuthContext(settings))
    for name in ('device_runtime', 'automation_runtime', 'production_repo', 'conversation_repo',
                 'source_repository', 'artifact_store', 'local_members_service', 'vault'):
        monkeypatch.setattr(main_module, name, None)

    def snapshot():
        databases = {}
        for path in tmp_path.rglob('*'):
            if path.is_file() and path.suffix in {'.sqlite', '.sqlite3', '.db'}:
                with sqlite3.connect(f'file:{path}?mode=ro', uri=True) as connection:
                    tables = [row[0] for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
                    databases[str(path.relative_to(tmp_path))] = {
                        name: sorted(connection.execute('SELECT * FROM "' + name.replace('"', '""') + '"').fetchall(), key=repr)
                        for name in tables}
        return databases, {str(path.relative_to(tmp_path)): path.read_bytes() if path.is_file() else None
                           for path in tmp_path.rglob('*')}

    def prepare():
        prepared = snapshot()  # Original member/schema and controlled monkeypatch preparation is complete.
        assert set(prepared[0]) == {'capability-members.sqlite3'}
        return prepared

    def assert_unchanged(prepared):
        # The original successful controlled projection already ran; this refusal must precede even a check.
        monkeypatch.setattr(main_module, 'pi_runtime_checks', forbidden)
        monkeypatch.setattr(capability_routes, 'packaged_skill_resources', forbidden)
        invalid = TestClient(main_module.app).get('/api/assistant/capabilities',
            headers={'X-Local-Member-Token': 'invalid-token'})
        assert invalid.status_code == 401
        assert snapshot() == prepared
        assert violations == []

    return SimpleNamespace(prepare=prepare, assert_unchanged=assert_unchanged)


@pytest.mark.parametrize('provider, endpoint', [
    ('lmstudio', 'http://127.0.0.1:1234/v1'), ('deepseek', 'https://api.deepseek.com'),
])
def test_trial_capabilities_recover_without_thinking_options(tmp_path, monkeypatch, provider, endpoint):
    from app.assistant_capability_routes import build_assistant_capability_router
    from app.config import Settings
    from app.workspace_settings import observed_workspace_settings, workspace_connection_revision

    root = tmp_path / 'original'
    monkeypatch.setenv('AI_VIDEO_DIARY_READ_ONLY_WORKSPACE_CONFIG_ROOT', str(root))
    app = FastAPI()
    app.include_router(build_assistant_capability_router(
        workspace_for=lambda: lambda request: 'local', member_for=lambda: lambda request, workspace: None,
        checks_for=lambda: lambda: [{'id': 'pi', 'version': '1.10.0', 'status': 'ready', 'reason': ''}],
        tools_for=lambda: {}, observed_settings_for=lambda workspace: observed_workspace_settings(workspace, Settings()),
        llm_connection_access=lambda request, workspace: None,
    ))
    client = TestClient(app, raise_server_exceptions=False)
    path = '/api/assistant/capabilities'
    (root / 'local').mkdir(parents=True)
    (root / 'local/config.json').write_text(json.dumps({
        'llm_provider': provider, 'llm_base_url': endpoint, 'llm_model': 'plain-model',
    }), encoding='utf-8')
    saved = tmp_path / 'moved'
    root.rename(saved)
    response = client.get(path)
    assert response.status_code == 200
    assert response.json()['default_llm'] is None
    assert {'/help', '/new', '/name <名称>', '/resume <会话ID>'} <= set(response.json()['application_commands'])
    saved.rename(root)
    restored = client.get(path).json()['default_llm']
    assert restored['thinking_levels'] == []
    assert restored['model'] == 'plain-model' and restored['connection_id'] == 'default'
    assert restored['revision'] == workspace_connection_revision('local')


def test_workspace_default_model_details_require_connection_access(tmp_path, monkeypatch):
    from app.workspace_settings import workspace_connection_lock, workspace_connection_revision
    monkeypatch.setenv('AI_VIDEO_DIARY_WORKSPACE_CONFIG_ROOT', str(tmp_path))
    from app.assistant_capability_routes import build_assistant_capability_router
    from app.config import Settings

    app = FastAPI()
    def require_connection_access(request, workspace_id):
        assert workspace_id == 'workspace-one'
        if request.headers.get('x-test-role') != 'owner':
            raise HTTPException(403, '连接需要授权')

    app.include_router(build_assistant_capability_router(
        workspace_for=lambda: lambda _request: 'workspace-one',
        member_for=lambda: lambda _request, _workspace: None,
        checks_for=lambda: lambda: [{'id': 'pi', 'version': '1.10.0', 'status': 'ready', 'reason': ''}],
        tools_for=lambda: {},
        observed_settings_for=lambda _workspace: Settings(
            llm_provider='deepseek', llm_model='deepseek-v4-pro', llm_thinking_level='high',
            llm_api_key_observation='present',
        ),
        llm_connection_access=require_connection_access,
    ))
    client = TestClient(app)
    path = '/api/assistant/capabilities'
    member = client.get(path)
    assert member.status_code == 200
    assert member.json()['default_llm'] == {'provider': 'deepseek', 'thinking_level': 'high'}
    owner = client.get(path, headers={'x-test-role': 'owner'})
    assert owner.status_code == 200
    assert owner.json()['default_llm'] == {
        'connection_id': 'default', 'revision': workspace_connection_revision('workspace-one'),
        'provider': 'deepseek', 'model': 'deepseek-v4-pro', 'name': 'DeepSeek V4 Pro',
        'thinking_level': 'high', 'thinking_levels': ['off', 'high', 'max'], 'configured': True,
    }
    with workspace_connection_lock('workspace-one'):
        busy = client.get(path, headers={'x-test-role': 'owner'}).json()['default_llm']
    assert 'revision' not in busy and 'connection_id' not in busy
    assert busy['model'] == 'deepseek-v4-pro'


@pytest.mark.parametrize('config_text', ['{"llm_provider":"deepseek","llm_model":"private-model"}', '{'])
def test_assistant_capabilities_describes_product_sdk_runtime(tmp_path, monkeypatch, assistant_capability_metadata_guard, config_text):
    monkeypatch.setenv('AI_VIDEO_DIARY_WORKSPACE_CONFIG_ROOT', str(tmp_path))
    workspace = tmp_path / 'workspace-one'
    workspace.mkdir()
    (workspace / 'config.json').write_text(config_text, encoding='utf-8')
    members = LocalMemberService(tmp_path / "capability-members.sqlite3")
    _member, token = members.join(members.create_invite_code(), "成员甲")
    monkeypatch.setattr(main_module, "local_members_service", members)
    monkeypatch.setattr(main_module, "current_workspace_id", lambda _request: "workspace-one")
    monkeypatch.setattr(main_module, "pi_runtime_checks", lambda: [{
        "id": "pi", "status": "ready", "version": "1.10.0", "reason": "隔离版本检查已通过。",
    }])
    prepared_metadata = assistant_capability_metadata_guard.prepare()
    response = TestClient(main_module.app).get(
        "/api/assistant/capabilities", headers={"X-Local-Member-Token": token},
    )
    assert response.status_code == 200
    assert '/new' in response.json()['application_commands']
    assert 'private-model' not in response.text
    if config_text == '{':
        assert response.json()['default_llm'] is None
    else:
        assert response.json()['default_llm']['provider'] == 'deepseek'
    capability = response.json()["pi_tui_commands"]
    assert capability["available"] is False
    assert capability["commands"] == []
    assert "inventory_version" not in capability
    assert response.json()["runtime"] == {
        "owner": "pi-coding-agent-sdk", "version": "1.10.0", "status": "ready",
        "reason": "隔离版本检查已通过。",
    }
    advertised = response.json()['skills']
    expected = {item.name for item in packaged_skill_resources()
                if item.status == 'connected' and 'read_creation_skill' in item.entrypoints
                and item.runtime_requirements.get('skill_version')}
    assert advertised['available'] is True
    assert set(advertised['names']) == expected
    assert 'editing-videos' in advertised['names']
    assert 'ffmpeg-skill' not in advertised['names']
    assert response.json()["prompt_templates"]["names"] == ["review-result"]
    assert response.json()["business_tools"] == {
        scope: list(tools) for scope, tools in ASSISTANT_BUSINESS_TOOLS.items()
    }
    assistant_capability_metadata_guard.assert_unchanged(prepared_metadata)


@pytest.mark.parametrize('error', [json.JSONDecodeError('bad manifest', '{', 0), RuntimeError('unexpected error')])
def test_capability_catalog_error_does_not_report_skills_available(monkeypatch, error):
    from app.config import Settings

    def fail_catalog():
        raise error

    monkeypatch.setattr(capability_routes, 'packaged_skill_resources', fail_catalog)
    app = FastAPI()
    app.include_router(capability_routes.build_assistant_capability_router(
        workspace_for=lambda: lambda _request: 'workspace-one',
        member_for=lambda: lambda _request, _workspace: None,
        checks_for=lambda: lambda: [{'id': 'pi', 'version': '1.10.0', 'status': 'ready', 'reason': ''}],
        tools_for=lambda: {},
        observed_settings_for=lambda _workspace: Settings(),
    ))
    client = TestClient(app)
    if isinstance(error, RuntimeError):
        with pytest.raises(RuntimeError, match='unexpected error'):
            client.get('/api/assistant/capabilities')
        return
    response = client.get('/api/assistant/capabilities')
    assert response.status_code == 200
    assert response.json()['skills']['available'] is False
    assert response.json()['skills']['names'] == []
    assert response.json()['runtime']['status'] == 'ready'
    assert '/new' in response.json()['application_commands']
    assert str(error) not in response.text


@pytest.mark.parametrize('damage', [
    'json', 'wrong-name', 'symlink', 'unsafe-permission', 'invalid-status', 'missing-manifest',
    'missing-document', 'version-override',
])
def test_skill_capability_and_fixed_references_isolate_a_damaged_import(tmp_path, monkeypatch, damage):
    from app.assistant.references import AssistantReferenceConflict
    from app.assistant.skill_references import validate_skill_reference
    from app.config import Settings

    resources = tmp_path / 'resources'
    extension = resources / 'agent-tools/diary_tools.ts'
    extension.parent.mkdir(parents=True)
    extension.touch()
    root = resources / 'agent_runtime/skills'
    shutil.copytree(Path(__file__).parents[1] / 'agent_runtime/skills', root)
    monkeypatch.setenv('AI_VIDEO_DIARY_PI_EXTENSION', str(extension))
    app = FastAPI()
    app.include_router(capability_routes.build_assistant_capability_router(
        workspace_for=lambda: lambda _request: 'fixture-workspace',
        member_for=lambda: lambda _request, _workspace: None,
        checks_for=lambda: lambda: [{'id': 'pi', 'version': '1.10.0', 'status': 'ready', 'reason': ''}],
        tools_for=lambda: {},
        observed_settings_for=lambda _workspace: Settings(),
    ))
    client = TestClient(app)
    endpoint = '/api/assistant/capabilities'
    healthy = client.get(endpoint).json()['skills']['names']
    assert len(healthy) == 7 and 'editing-videos' in healthy
    before = {item.name: item for item in packaged_skill_resources()}
    other = before['local-edit']
    selected = {'kind': 'skill', 'skill_name': other.name, 'version': other.runtime_requirements['skill_version']}
    optional = {'kind': 'skill', 'skill_name': 'editing-videos',
                'version': before['editing-videos'].runtime_requirements['skill_version']}
    assert validate_skill_reference(optional)['version'] == optional['version']

    manifest = root / 'editing-videos/manifest.json'
    document = manifest.with_name('SKILL.md')
    if damage == 'json':
        manifest.write_text('{', encoding='utf-8')
    elif damage == 'wrong-name':
        document.write_text(document.read_text(encoding='utf-8').replace('name: editing-videos', 'name: local-edit'), encoding='utf-8')
    elif damage == 'symlink':
        outside = tmp_path / 'outside.md'
        document.rename(outside)
        document.symlink_to(outside)
    elif damage == 'missing-manifest':
        manifest.unlink()
    elif damage == 'missing-document':
        document.unlink()
    else:
        data = json.loads(manifest.read_text(encoding='utf-8'))
        if damage == 'unsafe-permission':
            data['permissions'] = ['shell']
        elif damage == 'version-override':
            data['runtime']['skill_version'] = 'unapproved-version'
        else:
            data['catalog_status'] = []
        manifest.write_text(json.dumps(data), encoding='utf-8')

    response = client.get(endpoint)
    assert response.status_code == 200
    assert response.json()['skills']['available'] is True
    assert response.json()['skills']['names'] == [name for name in healthy if name != 'editing-videos']
    with pytest.raises(AssistantReferenceConflict):
        validate_skill_reference(optional)
    assert validate_skill_reference(selected)['version'] == selected['version']
    after = {item.name: item for item in packaged_skill_resources()}
    assert after['ffmpeg-skill'] == before['ffmpeg-skill']
    assert after['ffmpeg-skill'].status == 'catalog_only'
    if damage in {'wrong-name', 'symlink'}:
        assert after['editing-videos'].status == 'failed'


def test_conversation_resume_selects_persistent_current_for_trusted_member(tmp_path, monkeypatch):
    workspace = {"id": "workspace-one"}
    repo = ConversationRepository(tmp_path / "assistant.sqlite3")
    members = LocalMemberService(tmp_path / "members.sqlite3")
    _member, token = members.join(members.create_invite_code(), "成员甲")
    other, other_token = members.join(members.create_invite_code(), "成员乙")
    monkeypatch.setattr(main_module, "conversation_repo", repo)
    monkeypatch.setattr(main_module, "local_members_service", members)
    monkeypatch.setattr(main_module, "current_workspace_id", lambda _request: workspace["id"])
    client = TestClient(main_module.app)

    scope = {"scope_kind": "home", "scope_id": "home"}
    assert client.post("/api/assistant/conversations/current", json=scope).status_code == 403
    headers = {"X-Local-Member-Token": token}
    first = client.post("/api/assistant/conversations/current", json=scope, headers=headers)
    assert first.status_code == 200
    old_id = first.json()["id"]
    second = client.post("/api/assistant/conversations", json={**scope, "title": "新对话"}, headers=headers)
    assert second.status_code == 200
    new_id = second.json()["id"]
    client.patch(f"/api/assistant/conversations/{old_id}", json={"draft_text": "迟到的草稿保存"}, headers=headers)
    assert client.post("/api/assistant/conversations/current", json=scope, headers=headers).json()["id"] == new_id

    assert client.post(f"/api/assistant/conversations/{old_id}/resume", headers=headers).json()["id"] == old_id
    repo_after_restart = ConversationRepository(tmp_path / "assistant.sqlite3")
    assert repo_after_restart.current_or_create("workspace-one", members.resolve_member(token).member_id,
                                                "home", "home")["id"] == old_id
    assert client.get(f"/api/assistant/conversations/{old_id}", headers={"X-Local-Member-Token": other_token}).status_code == 404

    workspace["id"] = "workspace-two"
    assert client.get(f"/api/assistant/conversations/{old_id}", headers=headers).status_code == 404


def test_saved_conversation_redacts_credentials_without_keychain_access(tmp_path, monkeypatch, workspace_secrets_tool_double):
    from app import workspace_settings as workspace

    repo = ConversationRepository(tmp_path / "saved-conversation.sqlite3")
    members = LocalMemberService(tmp_path / "members.sqlite3")
    member, token = members.join(members.create_invite_code(), "成员甲")
    _, other_token = members.join(members.create_invite_code(), "成员乙")
    monkeypatch.setattr(main_module, "conversation_repo", repo)
    monkeypatch.setattr(main_module, "local_members_service", members)
    workspace_id = "history-credential-test"
    monkeypatch.setattr(main_module, "current_workspace_id", lambda _request: workspace_id)
    known = "syntheticKnownOldValue"
    formatted = "fixture-bearer-value"
    workspace.save_workspace_secret(workspace_id, "llm_api_key", known)
    assert workspace.read_workspace_secret(workspace_id, "llm_api_key") == known
    attempts = []

    def denied(arguments, *, command_input=None):
        attempts.append(arguments[0])
        return workspace_secrets_tool_double.run(arguments, command_input=command_input)

    workspace_secrets_tool_double.locked = True
    monkeypatch.setattr(workspace, "_run_security", denied)
    conversation = repo.current_or_create(workspace_id, member.member_id, "home", "home")
    draft = repo.save_draft(conversation["id"], workspace_id, member.member_id, "打开原对话", 0)
    turn, _ = repo.create_turn_idempotent(conversation["id"], workspace_id, member.member_id,
        "打开原对话", str(uuid4()), draft["draft_version"])
    reply = f"原回复 {known}。\nAuthorization: Bearer {formatted}"
    repo.append_event(turn["id"], {"type": "text_delta", "delta": "原回复 " + known[:10]})
    repo.append_event(turn["id"], {"type": "text_delta", "delta": known[10:] + "。\nAuthorization: Bearer " + formatted})
    repo.finish_turn(turn["id"], "completed", reply, {"kind": "conversation", "response": {"reply": reply}})

    client = TestClient(main_module.app)
    headers = {"X-Local-Member-Token": token}
    path = f"/api/assistant/conversations/{conversation['id']}"
    for response in (client.get(path, headers=headers), client.post(path + "/resume", headers=headers)):
        assert response.status_code == 200, response.text
        saved = response.json()["turns"][0]
        assert "原回复" in saved["assistant_text"] and "[已隐藏凭据]" in saved["assistant_text"]
        assert known not in response.text and formatted not in response.text
        assert known not in "".join(event.get("delta", "") for event in saved["events"])
        assert "Authorization: Bearer [已隐藏凭据]" in saved["result"]["response"]["reply"]
    assert client.get(path, headers={"X-Local-Member-Token": other_token}).status_code == 404
    assert attempts == []
    assert repo.get_turn(turn["id"])["assistant_text"] == reply


def test_new_video_draft_conversations_keep_input_and_reply_with_their_own_draft(tmp_path, monkeypatch):
    database = tmp_path / "assistant.sqlite3"
    repo = ConversationRepository(database)
    members = LocalMemberService(tmp_path / "members.sqlite3")
    _, token = members.join(members.create_invite_code(), "成员甲")
    _, other = members.join(members.create_invite_code(), "成员乙")
    monkeypatch.setattr(main_module, "conversation_repo", repo)
    monkeypatch.setattr(main_module, "local_members_service", members)
    monkeypatch.setattr(main_module, "current_workspace_id", lambda _request: "workspace-one")
    monkeypatch.setattr(main_module, "run_plan_turn", lambda _settings, *, message, **_: (f"读到：{message}", None))
    headers = {"X-Local-Member-Token": token}
    client = TestClient(main_module.app, headers=headers)
    current = "/api/assistant/conversations/current"
    home = {"scope_kind": "home", "scope_id": "home"}
    draft_a = {**home, "scope_id": f"draft:{uuid4()}"}
    draft_b = {**home, "scope_id": f"draft:{uuid4()}"}
    assert client.post(current, json={**home, "scope_id": "draft:not-a-uuid"}).status_code == 422
    home_result, a, b = [client.post(current, json=scope) for scope in (home, draft_a, draft_b)]
    assert [result.status_code for result in (home_result, a, b)] == [200, 200, 200]
    home_id, a_id, b_id = (result.json()["id"] for result in (home_result, a, b))
    assert len({home_id, a_id, b_id}) == 3

    message = "用已导入的素材做产品介绍"
    saved = client.patch(f"/api/assistant/conversations/{a_id}",
                         json={"draft_text": message, "expected_draft_version": a.json()["draft_version"]})
    assert saved.status_code == 200, saved.text
    response = client.post("/api/assistant/plan/turn", json={
        "message": message, "conversation_id": a_id, "client_request_id": str(uuid4()),
        "expected_draft_version": saved.json()["draft_version"],
    })
    assert response.status_code == 200, response.text
    assert client.get(f"/api/assistant/conversations/{a_id}", headers={"X-Local-Member-Token": other}).status_code == 404

    monkeypatch.setattr(main_module, "conversation_repo", ConversationRepository(database))
    reopened = client.post(current, json=draft_a).json()
    assert reopened["id"] == a_id
    assert [(turn["user_message"], turn["assistant_text"]) for turn in reopened["turns"]] == [(message, f"读到：{message}")]
    assert client.post(current, json=draft_b).json()["turns"] == []
    assert client.post(current, json=home).json()["turns"] == []


def test_unavailable_assistant_turn_retains_partial_reply_and_persisted_failure(tmp_path, monkeypatch):
    repo = ConversationRepository(tmp_path / "failed-assistant.sqlite3")
    members = LocalMemberService(tmp_path / "failed-members.sqlite3")
    _member, token = members.join(members.create_invite_code(), "成员甲")
    monkeypatch.setattr(main_module, "conversation_repo", repo)
    monkeypatch.setattr(main_module, "local_members_service", members)
    monkeypatch.setattr(main_module, "current_workspace_id", lambda _request: "workspace-one")
    monkeypatch.setattr(main_module, "_workspace_settings_for", lambda _workspace_id: SimpleNamespace(
        effective_llm_provider="test-provider", effective_llm_model="test-model",
        effective_llm_api_key=None,
    ))
    conversation = repo.current_or_create("workspace-one", members.resolve_member(token).member_id, "home", "home")

    calls = []
    def unavailable(_settings, *, turn_id, **_kwargs):
        calls.append(turn_id)
        repo.append_event(turn_id, {"type": "text_delta", "delta": "已读到部分上下文。"})
        failure = AssistantUnavailable("文字模型当前不可用；请检查设置。")
        failure.runtime_receipt = {"session_id": "scoped-session", "usage_status": "known",
                                   "provider_usage": {"input": 3, "output": 1, "totalTokens": 4}}
        raise failure

    monkeypatch.setattr(main_module, "run_plan_turn", unavailable)
    client = TestClient(main_module.app)
    headers = {"X-Local-Member-Token": token}
    message = "先检查当前方案"
    saved = client.patch(f"/api/assistant/conversations/{conversation['id']}", headers=headers, json={
        "draft_text": message, "expected_draft_version": conversation["draft_version"],
    })
    assert saved.status_code == 200
    request = {
        "conversation_id": conversation["id"], "message": message,
        "client_request_id": str(uuid4()), "expected_draft_version": saved.json()["draft_version"],
    }
    response = client.post("/api/assistant/plan/turn", headers=headers, json=request)
    assert response.status_code == 503
    saved = ConversationRepository(tmp_path / "failed-assistant.sqlite3").list_turns(conversation["id"])[0]
    assert saved["status"] == "failed"
    assert saved["assistant_text"] == "已读到部分上下文。"
    assert saved["result"]["kind"] == "failure"
    # Old rows can already contain unsafe trace fragments. Both history routes
    # must redact them on read, without rewriting the persisted receipt.
    legacy_events = [
        {"type": "tool_end", "step": 1, "references": {"output_reference": "/Users/example/private.mp4",
            "request_id": "request-1", "output_ref": "C:/Users/example/private.mp4"}, "thinking": "private reasoning"},
        {"type": "nested_tool", "step": 2, "references": {"output_reference": "https://host/private",
            "artifact_ref": "artifacts/../private.mp4"}},
        {"type": "nested_tool", "step": 3, "references": {"output_reference": "artifacts/task/job/preview.mp4",
            "artifact_ref": "narration://artifact/audio-key"}},
    ]
    with repo._connect() as connection:
        connection.execute("UPDATE assistant_conversation_turns SET result_json=? WHERE id=?",
                           (json.dumps({**saved["result"], "trace_events": legacy_events}), saved["id"]))
    history = client.get(f"/api/assistant/conversations/{conversation['id']}", headers=headers)
    assert history.status_code == 200
    stored = history.json()["turns"][0]["result"]["trace_events"]
    assert stored[0]["references"] == {"request_id": "request-1"}
    assert "thinking" not in stored[0] and not stored[1]["references"]
    assert stored[2]["references"] == legacy_events[2]["references"]
    trace_url = f"/api/assistant/turns/{saved['id']}/trace"
    projected = client.get(trace_url, headers=headers)
    assert projected.status_code == 200
    trace = projected.json()
    assert trace["session_id"] == "scoped-session" and trace["provider_usage"]["totalTokens"] == 4
    assert sum(ref["kind"] == "output" for ref in trace["associations"]) == 2
    assert "private" not in projected.text
    assert repo.get_turn(saved["id"])["result"]["trace_events"] == legacy_events
    _, other_token = members.join(members.create_invite_code(), "成员乙")
    assert client.get(trace_url, headers={"X-Local-Member-Token": other_token}).status_code == 404
    replay = client.post("/api/assistant/plan/turn", headers=headers, json=request)
    assert replay.status_code == 503
    assert len(calls) == 1  # A failed durable turn is not automatically re-run on HTTP retry.


def test_assistant_draft_cas_and_unpersisted_recovery_preserve_newer_text(tmp_path, monkeypatch):
    from test_production_foundation import edit_adoption_no_execution
    forbidden = edit_adoption_no_execution(monkeypatch)
    monkeypatch.setattr(main_module, "_creation_task_script_generator_for", forbidden)
    repo = ConversationRepository(tmp_path / "assistant.sqlite3")
    members = LocalMemberService(tmp_path / "members.sqlite3")
    _member, token = members.join(members.create_invite_code(), "成员甲")
    monkeypatch.setattr(main_module, "conversation_repo", repo)
    monkeypatch.setattr(main_module, "local_members_service", members)
    monkeypatch.setattr(main_module, "current_workspace_id", lambda _request: "workspace-one")
    headers = {"X-Local-Member-Token": token}
    client = TestClient(main_module.app)
    conversation = client.post("/api/assistant/conversations/current", headers=headers, json={
        "scope_kind": "home", "scope_id": "home",
    }).json()
    path = f"/api/assistant/conversations/{conversation['id']}"
    missing_version = client.patch(path, headers=headers, json={"draft_text": "第一句"})
    assert missing_version.status_code == 422
    saved = client.patch(path, headers=headers, json={
        "draft_text": "需要恢复的原句", "expected_draft_version": conversation["draft_version"],
    })
    assert saved.status_code == 200 and saved.json()["draft_version"] == 1
    # A stale draft must not independently change the title that follows it.
    rejected = client.patch(path, headers=headers, json={
        "draft_text": "不能覆盖原句", "expected_draft_version": 0,
        "title": "不能提前保存的名称",
    })
    assert rejected.status_code == 409
    unchanged = client.get(path, headers=headers).json()
    assert unchanged["draft_text"] == saved.json()["draft_text"]
    assert unchanged["draft_version"] == saved.json()["draft_version"]
    assert unchanged["title"] == saved.json()["title"]

    request_id = str(uuid4())
    restore_payload = {
        "client_request_id": request_id, "user_message": "需要恢复的原句",
        "expected_draft_version": saved.json()["draft_version"],
    }
    restored = client.post(path + "/restore-unpersisted-turn", headers=headers, json=restore_payload)
    assert restored.status_code == 200
    assert restored.json()["status"] == "restored"
    assert restored.json()["conversation"]["draft_text"] == "需要恢复的原句"
    assert restored.json()["conversation"]["draft_version"] == 2
    duplicate_restore = client.post(path + "/restore-unpersisted-turn", headers=headers, json=restore_payload)
    assert duplicate_restore.status_code == 200
    assert duplicate_restore.json()["status"] == "already_recovered"
    assert duplicate_restore.json()["conversation"]["draft_version"] == 2

    newer = client.patch(path, headers=headers, json={
        "draft_text": "后来输入的新句", "expected_draft_version": 2,
    })
    assert newer.status_code == 200 and newer.json()["draft_version"] == 3
    stale_restore = client.post(path + "/restore-unpersisted-turn", headers=headers, json={
        "client_request_id": str(uuid4()), "user_message": "需要恢复的原句", "expected_draft_version": 2,
    })
    assert stale_restore.status_code == 409
    after = client.get(path, headers=headers)
    assert after.status_code == 200
    assert after.json()["draft_text"] == "后来输入的新句"
    assert after.json()["draft_version"] == 3


def test_material_library_turn_without_selection_is_read_only_and_replayed_once(tmp_path, monkeypatch):
    repo = ConversationRepository(tmp_path / "assistant.sqlite3")
    members = LocalMemberService(tmp_path / "members.sqlite3")
    _member, token = members.join(members.create_invite_code(), "成员甲")
    monkeypatch.setattr(main_module, "conversation_repo", repo)
    monkeypatch.setattr(main_module, "local_members_service", members)
    monkeypatch.setattr(main_module, "current_workspace_id", lambda _request: "workspace-one")
    monkeypatch.setattr(main_module, "_workspace_settings_for", lambda _workspace_id: SimpleNamespace(
        effective_llm_provider="test-provider", effective_llm_model="test-model",
        effective_llm_api_key=None,
    ))
    monkeypatch.setattr(MaterialLibraryHTTPAdapter, "get_production_material", lambda _adapter, *_args, **_kwargs:
                        (_ for _ in ()).throw(AssertionError("No material may be guessed without selection")))
    calls = []
    monkeypatch.setattr(main_module, "run_plan_turn", lambda _settings, **kwargs:
                        (calls.append(kwargs) or ("素材库可查询 3 项。", None)))
    headers = {"X-Local-Member-Token": token}
    client = TestClient(main_module.app)
    created = client.post("/api/assistant/conversations/current", headers=headers, json={
        "scope_kind": "material", "scope_id": "library",
    })
    assert created.status_code == 200
    message = "查看素材库状态"
    saved = client.patch(f"/api/assistant/conversations/{created.json()['id']}", headers=headers, json={
        "draft_text": message, "expected_draft_version": created.json()["draft_version"],
    })
    request = {
        "conversation_id": created.json()["id"], "message": message, "selection": None,
        "client_request_id": str(uuid4()), "expected_draft_version": saved.json()["draft_version"],
    }
    response = client.post("/api/assistant/material/turn", headers=headers, json=request)
    assert response.status_code == 200, response.text
    assert response.json()["draft_version"] == saved.json()["draft_version"] + 1
    assert calls[0]["material_selection"] is None
    replay = client.post("/api/assistant/material/turn", headers=headers, json=request)
    assert replay.status_code == 200 and replay.json() == response.json()
    assert len(calls) == 1
    indexed = client.get("/api/assistant/conversations?scope_kind=material&scope_id=library", headers=headers)
    assert indexed.status_code == 200
    assert [item["id"] for item in indexed.json()["items"]] == [created.json()["id"]]
