"""Focused tests for the Supabase auth + workspace partitioning boundary."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest import mock

import jwt as pyjwt
import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi.testclient import TestClient
from fastapi import FastAPI, Request

import app.main as main_module
from app.auth import (
    SupabaseAuthContext,
    UnauthorizedError,
    extract_bearer_token,
)
from app.config import Settings
from app.repository import (
    LEGACY_WORKSPACE_ID,
    EpisodeRepository,
    WorkspaceContextRequiredError,
    active_workspace_id,
    load_preference_state_payload,
    reset_workspace_context,
    save_preference_state_payload,
    set_auth_enabled,
    set_workspace_context,
)

ISSUER = "https://example.supabase.co/auth/v1"
AUDIENCE = "authenticated"


def _make_rsa_keypair():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_pem = key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return private_pem, public_pem


def _make_ec_keypair():
    key = ec.generate_private_key(ec.SECP256R1())
    private_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_pem = key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return private_pem, public_pem


def _sign_token(
    user_id: str,
    *,
    issuer: str = ISSUER,
    audience: str = AUDIENCE,
    exp: datetime | None = None,
    key: bytes | None = None,
) -> str:
    private_pem = key or _make_rsa_keypair()[0]
    payload = {
        "sub": user_id,
        "iss": issuer,
        "aud": audience,
        "exp": exp if exp is not None else datetime.now(UTC) + timedelta(hours=1),
        "role": "authenticated",
    }
    return pyjwt.encode(payload, private_pem, algorithm="RS256", headers={"kid": "k1"})


def _auth_enabled_settings(tmp_path) -> Settings:
    return Settings(
        deepseek_api_key="sk-test",
        supabase_url="https://example.supabase.co",
        supabase_publishable_key="anon-key",
        database_path=str(tmp_path / "db.sqlite"),
    )


def _fake_jwks_client(public_pem: bytes):
    class FakeClient:
        def get_signing_key_from_jwt(self, token):
            return SimpleNamespace(key=public_pem)

    return FakeClient()


@pytest.fixture
def auth_ctx(tmp_path):
    private_pem, public_pem = _make_rsa_keypair()
    settings = _auth_enabled_settings(tmp_path)
    ctx = SupabaseAuthContext(settings)
    ctx._jwks_client = lambda: _fake_jwks_client(public_pem)
    # Product-endpoint tests that are unrelated to onboarding explicitly model
    # an already-completed workspace. Tests for the completion gate override it.
    ctx.is_onboarding_complete = lambda user_id, workspace_id, access_token: True
    return ctx, settings, private_pem, public_pem


# ── Token extraction ────────────────────────────────────────────────────


def test_extract_bearer_token_variants():
    from fastapi import Request

    assert extract_bearer_token(Request({"type": "http", "headers": []})) is None

    scope = {
        "type": "http",
        "headers": [(b"authorization", b"Bearer abc.def.ghi")],
    }
    assert extract_bearer_token(Request(scope)) == "abc.def.ghi"

    scope = {
        "type": "http",
        "headers": [(b"authorization", b"Basic dXNlcjpwYXNz")],
    }
    assert extract_bearer_token(Request(scope)) is None


# ── JWT verification ────────────────────────────────────────────────────


def test_jwks_url_uses_supabase_discovery_endpoint(tmp_path):
    ctx = SupabaseAuthContext(_auth_enabled_settings(tmp_path))

    assert ctx.jwks_url == (
        "https://example.supabase.co/auth/v1/.well-known/jwks.json"
    )


def test_verify_token_returns_sub_for_valid_token(auth_ctx):
    ctx, _, private_pem, _ = auth_ctx
    token = _sign_token("user-123", key=private_pem)
    assert ctx.verify_token(token)["sub"] == "user-123"


def test_verify_token_accepts_supabase_es256_signing_key(tmp_path):
    private_pem, public_pem = _make_ec_keypair()
    ctx = SupabaseAuthContext(_auth_enabled_settings(tmp_path))
    ctx._jwks_client = lambda: _fake_jwks_client(public_pem)
    payload = {
        "sub": "user-es256",
        "iss": ISSUER,
        "aud": AUDIENCE,
        "exp": datetime.now(UTC) + timedelta(hours=1),
        "role": "authenticated",
    }
    token = pyjwt.encode(
        payload,
        private_pem,
        algorithm="ES256",
        headers={"kid": "ec-key"},
    )

    assert ctx.verify_token(token)["sub"] == "user-es256"


def test_verify_token_rejects_wrong_audience(auth_ctx):
    ctx, _, private_pem, _ = auth_ctx
    token = _sign_token("user-123", audience="wrong-audience", key=private_pem)
    with pytest.raises(UnauthorizedError):
        ctx.verify_token(token)


def test_verify_token_rejects_expired_token(auth_ctx):
    ctx, _, private_pem, _ = auth_ctx
    token = _sign_token(
        "user-123",
        exp=datetime.now(UTC) - timedelta(seconds=1),
        key=private_pem,
    )
    with pytest.raises(UnauthorizedError):
        ctx.verify_token(token)


def test_verify_token_rejects_when_auth_disabled():
    ctx = SupabaseAuthContext(Settings(deepseek_api_key="sk-test"))
    with pytest.raises(UnauthorizedError):
        ctx.verify_token("anything")


# ── Workspace membership resolution ─────────────────────────────────────


def test_resolve_workspace_prefers_owner_role(auth_ctx):
    ctx, _, _, _ = auth_ctx

    class FakeResponse:
        status_code = 200
        content = json.dumps([
            {"workspace_id": "ws-member", "role": "member"},
            {"workspace_id": "ws-owner", "role": "owner"},
        ]).encode()

        def json(self):
            return json.loads(self.content)

    with mock.patch("app.auth.httpx.get", return_value=FakeResponse()):
        assert ctx.resolve_workspace_id("user-1", "user-token") == "ws-owner"

def test_resolve_workspace_returns_none_when_no_membership(auth_ctx):
    ctx, _, _, _ = auth_ctx

    class FakeResponse:
        status_code = 200
        content = b"[]"

        def json(self):
            return json.loads(self.content)

    with mock.patch("app.auth.httpx.get", return_value=FakeResponse()):
        assert ctx.resolve_workspace_id("user-1", "user-token") is None


def test_resolve_workspace_reports_unavailable_on_upstream_error(auth_ctx):
    from app.auth import AuthDependencyUnavailableError
    ctx, _, _, _ = auth_ctx

    class FakeResponse:
        status_code = 500
        content = b"boom"

    with mock.patch("app.auth.httpx.get", return_value=FakeResponse()), pytest.raises(
        AuthDependencyUnavailableError
    ):
        ctx.resolve_workspace_id("user-1", "user-token")


def test_complete_onboarding_uses_user_token_and_scoped_rpc(auth_ctx):
    ctx, _, _, _ = auth_ctx

    class FakeResponse:
        status_code = 200
        content = b"true"

        def json(self):
            return json.loads(self.content)

    with mock.patch("app.auth.httpx.post", return_value=FakeResponse()) as post:
        ctx.complete_onboarding("user-a", "ws-a", "user-token")

    args, kwargs = post.call_args
    assert args[0].endswith("/rest/v1/rpc/complete_own_onboarding")
    assert kwargs["headers"]["apikey"] == "anon-key"
    assert kwargs["headers"]["Authorization"] == "Bearer user-token"
    assert kwargs["json"] == {"target_workspace_id": "ws-a"}


def test_is_onboarding_complete_reads_only_the_resolved_workspace(auth_ctx):
    ctx, _, _, _ = auth_ctx

    class FakeResponse:
        status_code = 200
        content = b'[{"completed_at":"2026-08-14T00:00:00+00:00"}]'

        def json(self):
            return json.loads(self.content)

    # Use the implementation rather than the fixture's completed-workspace
    # default to verify the trusted lookup's request scope.
    ctx.is_onboarding_complete = SupabaseAuthContext.is_onboarding_complete.__get__(ctx)
    with mock.patch("app.auth.httpx.get", return_value=FakeResponse()) as get:
        assert ctx.is_onboarding_complete("user-a", "ws-a", "user-token") is True

    _, kwargs = get.call_args
    assert kwargs["params"] == {
        "workspace_id": "eq.ws-a",
        "user_id": "eq.user-a",
        "select": "completed_at",
    }
    assert kwargs["headers"]["Authorization"] == "Bearer user-token"


@pytest.mark.parametrize("stage", ["membership", "onboarding"])
@pytest.mark.parametrize("failure", ["timeout", "upstream", "invalid_json", "invalid_shape"])
def test_unavailable_auth_read_returns_fixed_503_before_conversation_write(auth_ctx, monkeypatch, stage, failure):
    ctx, settings, private_pem, _ = auth_ctx
    ctx.is_onboarding_complete = SupabaseAuthContext.is_onboarding_complete.__get__(ctx)
    monkeypatch.setattr(main_module, "auth_context", ctx)
    monkeypatch.setattr(main_module, "settings", settings)
    handler = mock.Mock(side_effect=AssertionError("unverified access must not reach the conversation handler"))
    monkeypatch.setattr(main_module, "_assistant_conversation_for_request", handler)
    calls = []
    def read(request):
        calls.append(request)
        current_stage = "membership" if request.url.path.endswith("/workspace_members") else "onboarding"
        if current_stage == stage:
            if failure == "timeout":
                raise httpx.ConnectTimeout("private URL and credential must not escape", request=request)
            if failure == "upstream":
                return httpx.Response(503, text="private upstream detail")
            if failure == "invalid_json":
                return httpx.Response(200, text="private invalid JSON")
            return httpx.Response(200, json=[{}])
        return httpx.Response(200, json=[{"workspace_id": "ws-a", "role": "owner"}])
    with httpx.Client(transport=httpx.MockTransport(read)) as transport:
        ctx.bind_http_client(transport)
        response = TestClient(main_module.app).patch("/api/assistant/conversations/existing",
            json={"draft_text": "保留尚未保存的草稿", "expected_draft_version": 0},
            headers={"Authorization": "Bearer " + _sign_token("user-a", key=private_pem)})
    assert response.status_code == 503
    assert response.json() == {"error": "auth_dependency_unavailable",
        "detail": "暂时无法核实工作区访问权限或初始化状态，请稍后重试。"}
    assert len(calls) == (1 if stage == "membership" else 2)
    handler.assert_not_called()


@pytest.mark.parametrize("stage, status, rows", [
    ("membership", 200, []), ("membership", 401, []), ("membership", 403, []),
    ("onboarding", 200, []), ("onboarding", 200, [{"completed_at": None}]), ("onboarding", 403, []),
])
def test_verified_auth_denials_still_return_403_before_conversation_write(auth_ctx, monkeypatch, stage, status, rows):
    ctx, settings, private_pem, _ = auth_ctx
    ctx.is_onboarding_complete = SupabaseAuthContext.is_onboarding_complete.__get__(ctx)
    monkeypatch.setattr(main_module, "auth_context", ctx)
    monkeypatch.setattr(main_module, "settings", settings)
    handler = mock.Mock(side_effect=AssertionError("denied access must not reach the conversation handler"))
    monkeypatch.setattr(main_module, "_assistant_conversation_for_request", handler)
    def read(request):
        current_stage = "membership" if request.url.path.endswith("/workspace_members") else "onboarding"
        return (httpx.Response(status, json=rows) if current_stage == stage else
            httpx.Response(200, json=[{"workspace_id": "ws-a", "role": "owner"}]))
    with httpx.Client(transport=httpx.MockTransport(read)) as transport:
        ctx.bind_http_client(transport)
        response = TestClient(main_module.app).patch("/api/assistant/conversations/existing",
            json={"draft_text": "尚未保存", "expected_draft_version": 0},
            headers={"Authorization": "Bearer " + _sign_token("user-a", key=private_pem)})
    assert response.status_code == 403 and response.json()["error"] == "forbidden"
    handler.assert_not_called()


def test_missing_token_still_returns_401_without_remote_or_conversation_access(auth_ctx, monkeypatch):
    ctx, settings, _, _ = auth_ctx
    monkeypatch.setattr(main_module, "auth_context", ctx)
    monkeypatch.setattr(main_module, "settings", settings)
    handler = mock.Mock(side_effect=AssertionError("missing identity must not reach the conversation handler"))
    monkeypatch.setattr(main_module, "_assistant_conversation_for_request", handler)
    with mock.patch("app.auth.httpx.get") as read:
        response = TestClient(main_module.app).patch("/api/assistant/conversations/existing", json={})
    assert response.status_code == 401 and response.json()["error"] == "unauthorized"
    read.assert_not_called()
    handler.assert_not_called()


# ── Middleware: 401 vs 403 vs 200 ───────────────────────────────────────


def test_public_endpoints_skip_auth_when_enabled(auth_ctx, monkeypatch):
    ctx, settings, _, _ = auth_ctx
    monkeypatch.setattr(main_module, "auth_context", ctx)
    monkeypatch.setattr(main_module, "settings", settings)
    # The packaged runtime enables this repository guard too. Without it, a
    # public route can silently fall back to local and conceal a missing scope.
    monkeypatch.setattr("app.repository._AUTH_ENABLED", True)
    reader = mock.Mock(side_effect=AssertionError("anonymous probe must not read workspace settings"))
    monkeypatch.setattr(main_module, "_workspace_settings_for", reader)
    monkeypatch.setattr(main_module, "_workspace_observed_settings_for", reader)

    client = TestClient(main_module.app)
    assert client.get("/api/version").status_code == 200
    assert client.get("/api/system/status").status_code == 200
    assert client.get("/api/setup/preflight").status_code == 200
    assert client.get("/api/runtime/health").status_code == 401
    reader.assert_not_called()


@pytest.mark.parametrize("blocked_check", ["identity", "membership", "device", "onboarding"])
def test_slow_auth_does_not_block_public_or_other_workspace_requests(auth_ctx, monkeypatch, blocked_check):
    ctx, settings, private_pem, _ = auth_ctx
    entered, release = threading.Event(), threading.Event()
    loop_thread = threading.get_ident()
    checks, contexts = [], []
    workspaces = {"slow-user": "ws-a", "fast-user": "ws-b"}

    def check(stage, user_id):
        checks.append((stage, user_id))
        if stage == blocked_check and user_id == "slow-user":
            entered.set()
            assert release.wait(timeout=5), "auth blocked the event loop before it could release this check"

    verify_token = ctx.verify_token
    def verify(token):
        claims = verify_token(token)
        check("identity", claims["sub"])
        return claims

    def membership(user_id, access_token, *, selected_workspace_id=None):
        check("membership", user_id)
        assert selected_workspace_id == workspaces[user_id]
        return selected_workspace_id

    def device_identity(request, accounts):
        principal = request.state.principal
        check("device", principal.user_id)
        return main_module.CompanionIdentity("device", principal.workspace_id, principal.user_id, None, "member")

    def onboarding(user_id, workspace_id, access_token):
        check("onboarding", user_id)
        assert workspace_id == workspaces[user_id]
        return True

    def set_context(workspace_id):
        assert threading.get_ident() == loop_thread
        contexts.append(("set", workspace_id))
        return set_workspace_context(workspace_id)

    def reset_context(token):
        assert threading.get_ident() == loop_thread
        contexts.append(("reset", active_workspace_id()))
        reset_workspace_context(token)
        with pytest.raises(WorkspaceContextRequiredError):
            active_workspace_id()

    monkeypatch.setattr(ctx, "verify_token", verify)
    monkeypatch.setattr(ctx, "resolve_workspace_id", membership)
    monkeypatch.setattr(ctx, "is_onboarding_complete", onboarding)
    monkeypatch.setattr(main_module, "auth_context", ctx)
    monkeypatch.setattr(main_module, "settings", settings)
    monkeypatch.setattr(main_module, "require_companion_identity", device_identity)
    monkeypatch.setattr(main_module, "DeviceAccountService", lambda *args: mock.sentinel.accounts)
    monkeypatch.setattr(main_module, "trusted_device_credential", lambda: mock.sentinel.credential)
    monkeypatch.setattr(main_module, "set_workspace_context", set_context)
    monkeypatch.setattr(main_module, "reset_workspace_context", reset_context)
    monkeypatch.setattr("app.repository._AUTH_ENABLED", True)
    app = FastAPI()
    app.middleware("http")(main_module.auth_boundary_middleware)
    app.add_api_route("/api/version", next(route.endpoint for route in main_module.app.routes if route.name == "get_version"))

    @app.api_route("/test/workspace", methods=["GET"])
    @app.api_route(main_module.DEVICE_INVITE_ACCEPT_PATH, methods=["POST"])
    async def echo_identity(request: Request):
        principal = request.state.principal
        if principal.workspace_id is None:
            with pytest.raises(WorkspaceContextRequiredError):
                active_workspace_id()
            return {"user_id": principal.user_id, "workspace_id": None}
        assert request.state.companion_identity.workspace_id == principal.workspace_id
        return {"user_id": principal.user_id, "workspace_id": active_workspace_id()}

    headers = {user: {"Authorization": "Bearer " + _sign_token(user, key=private_pem),
        "X-Workspace-Id": workspace} for user, workspace in workspaces.items()}

    async def concurrent_requests():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            # Identity-only acceptance must also yield while JWT verification waits.
            identity_only = blocked_check == "identity"
            slow = asyncio.create_task(client.request("POST" if identity_only else "GET",
                main_module.DEVICE_INVITE_ACCEPT_PATH if identity_only else "/test/workspace",
                headers={"Authorization": headers["slow-user"]["Authorization"]} if identity_only else headers["slow-user"]))
            try:
                assert await asyncio.to_thread(entered.wait, 2)
                public, other = await asyncio.wait_for(asyncio.gather(
                    client.get("/api/version"), client.get("/test/workspace", headers=headers["fast-user"])), timeout=2)
                assert public.status_code == 200
                assert other.status_code == 200 and other.json() == {"user_id": "fast-user", "workspace_id": "ws-b"}
                assert not slow.done() and not release.is_set()
            finally:
                release.set()
                response = await slow
            assert response.status_code == 200
            assert response.json() == {"user_id": "slow-user", "workspace_id": None if identity_only else "ws-a"}
            with pytest.raises(WorkspaceContextRequiredError):
                active_workspace_id()

    asyncio.run(concurrent_requests())
    expected_contexts = [("set", "ws-b"), ("reset", "ws-b")]
    if blocked_check == "identity":
        assert [stage for stage, user in checks if user == "slow-user"] == ["identity"]
    else:
        expected_contexts += [("set", "ws-a"), ("reset", "ws-a")]
        assert [stage for stage, user in checks if user == "slow-user"] == ["identity", "membership", "device", "onboarding"]
    assert contexts == expected_contexts


def test_runtime_health_authenticates_before_workspace_read_and_supports_initialization(auth_ctx, monkeypatch):
    ctx, settings, private_pem, _ = auth_ctx
    ctx.resolve_workspace_id = lambda user_id, access_token: None
    ctx.is_onboarding_complete = mock.Mock(return_value=False)
    monkeypatch.setattr(main_module, "auth_context", ctx)
    monkeypatch.setattr(main_module, "settings", settings)
    monkeypatch.setattr("app.repository._AUTH_ENABLED", True)
    reader = mock.Mock(return_value=settings)
    probe = mock.Mock(return_value={"summary": {"total": 0, "ready": 0, "missing": 0, "degraded": 0, "invalid": 0},
        "items": [], "feature_gates": []})
    active_reader = mock.Mock(side_effect=AssertionError("Runtime health must not read workspace secrets"))
    monkeypatch.setattr(main_module, "_workspace_settings_for", active_reader)
    monkeypatch.setattr(main_module, "_workspace_observed_settings_for", reader)
    monkeypatch.setattr(main_module, "runtime_health", probe)
    client = TestClient(main_module.app)
    assert client.get("/api/runtime/health").status_code == 401
    assert client.get("/api/runtime/health", headers={"Authorization": "Bearer invalid"}).status_code == 401
    headers = {"Authorization": "Bearer " + _sign_token("user-a", key=private_pem)}
    assert client.get("/api/runtime/health", headers=headers).status_code == 403
    reader.assert_not_called()
    probe.assert_not_called()
    ctx.resolve_workspace_id = lambda user_id, access_token: "verified-workspace"
    assert client.get("/api/runtime/health", headers=headers).status_code == 200
    reader.assert_called_once_with("verified-workspace")
    probe.assert_called_once_with(settings, "verified-workspace")
    active_reader.assert_not_called()
    ctx.is_onboarding_complete.assert_not_called()












def test_incomplete_onboarding_can_reach_repair_endpoints(auth_ctx, monkeypatch):
    ctx, settings, private_pem, _ = auth_ctx
    ctx.resolve_workspace_id = lambda user_id, access_token: "ws-a"
    ctx.is_onboarding_complete = mock.Mock(return_value=False)
    ctx.complete_onboarding = mock.Mock()
    monkeypatch.setattr(main_module, "auth_context", ctx)
    monkeypatch.setattr(main_module, "settings", settings)
    monkeypatch.setattr(
        main_module,
        "workspace_preflight",
        lambda current_settings: {"overall": "blocked", "checks": []},
    )

    token = _sign_token("user-a", key=private_pem)
    client = TestClient(main_module.app)
    settings_response = client.get(
        "/api/settings/runtime",
        headers={"Authorization": f"Bearer {token}"},
    )
    completion_response = client.post(
        "/api/onboarding/complete",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert settings_response.status_code == 200
    assert completion_response.status_code == 409
    ctx.is_onboarding_complete.assert_not_called()
    ctx.complete_onboarding.assert_not_called()


def test_onboarding_completion_rechecks_preflight_before_writing(
    auth_ctx,
    monkeypatch,
):
    ctx, settings, private_pem, _ = auth_ctx
    ctx.resolve_workspace_id = lambda user_id, access_token: "ws-a"
    ctx.complete_onboarding = mock.Mock()
    monkeypatch.setattr(main_module, "auth_context", ctx)
    monkeypatch.setattr(main_module, "settings", settings)
    monkeypatch.setattr(
        main_module,
        "workspace_preflight",
        lambda current_settings: {"overall": "blocked", "checks": []},
    )

    token = _sign_token("user-a", key=private_pem)
    response = TestClient(main_module.app).post(
        "/api/onboarding/complete",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 409
    ctx.complete_onboarding.assert_not_called()


def test_onboarding_completion_persists_only_after_ready_preflight(
    auth_ctx,
    monkeypatch,
    tmp_path,
):
    ctx, settings, private_pem, _ = auth_ctx
    ctx.resolve_workspace_id = lambda user_id, access_token: "ws-a"
    ctx.complete_onboarding = mock.Mock()
    monkeypatch.setattr(main_module, "auth_context", ctx)
    monkeypatch.setattr(main_module, "settings", settings)
    repo = EpisodeRepository(database_path=tmp_path / "onboarding.sqlite")
    monkeypatch.setattr(main_module, "repo", repo)
    monkeypatch.setattr(
        main_module,
        "workspace_preflight",
        lambda current_settings: {"overall": "ready", "checks": []},
    )

    token = _sign_token("user-a", key=private_pem)
    response = TestClient(main_module.app).post(
        "/api/onboarding/complete",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert response.json() == {"workspace_id": "ws-a", "completed": True}
    assert repo.all(workspace_id="ws-a") == []
    ctx.complete_onboarding.assert_called_once_with("user-a", "ws-a", token)


def test_local_onboarding_completion_uses_local_workspace(monkeypatch, tmp_path):
    from app.local_members import LocalMemberService

    local_settings = Settings(database_path=str(tmp_path / "local-onboarding.sqlite"))
    local_auth_context = SupabaseAuthContext(local_settings)
    local_repo = EpisodeRepository(database_path=tmp_path / "local-onboarding.sqlite")
    monkeypatch.setattr(main_module, "auth_context", local_auth_context)
    monkeypatch.setattr(main_module, "settings", local_settings)
    members = LocalMemberService(local_settings.database_path)
    _, token = members.join(members.create_invite_code(), "新成员")
    monkeypatch.setattr(main_module, "local_members_service", members)
    monkeypatch.setattr(main_module, "repo", local_repo)
    monkeypatch.setattr(
        main_module,
        "workspace_preflight",
        lambda current_settings: {"overall": "ready", "checks": []},
    )

    client = TestClient(main_module.app)
    headers = {"X-Local-Member-Token": token}
    assert not client.get("/api/members/whoami", headers=headers).json()["onboarding_complete"]
    assert client.post("/api/onboarding/complete").status_code == 401
    assert client.post("/api/onboarding/complete", headers={"X-Local-Member-Token": "invalid"}).status_code == 401
    response = client.post("/api/onboarding/complete", headers=headers)
    assert client.get("/api/members/whoami", headers=headers).json()["onboarding_complete"]
    assert not members.whoami(None)[0].onboarding_complete
    assert LocalMemberService(local_settings.database_path).whoami(token)[0].onboarding_complete


    assert response.status_code == 200
    assert response.json() == {
        "workspace_id": LEGACY_WORKSPACE_ID,
        "completed": True,
    }
    assert local_repo.all(workspace_id=LEGACY_WORKSPACE_ID) == []


# ── Migration: legacy rows become 'local', partitioned queries ─────────


def test_migration_partitions_legacy_rows_as_local(tmp_path, monkeypatch):
    import app.repository as repository_module

    monkeypatch.setattr(repository_module, "_AUTH_ENABLED", False)
    db_path = tmp_path / "legacy.sqlite"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE episodes (
                id TEXT PRIMARY KEY,
                episode_date TEXT NOT NULL UNIQUE,
                payload TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO episodes (id, episode_date, payload, updated_at) "
            "VALUES (?, ?, ?, ?)",
            (
                "ep_legacy",
                "2026-01-01",
                json.dumps({
                    "id": "ep_legacy",
                    "day_number": 1,
                    "episode_date": "2026-01-01",
                    "status": "created",
                    "intake_mode": "planned_single",
                    "topics": [],
                }),
                "2026-01-01T00:00:00+00:00",
            ),
        )

    repo = EpisodeRepository(database_path=db_path)
    # Legacy row is assigned the reserved local workspace
    assert repo.get("ep_legacy").workspace_id == "local"

    # A fresh authenticated workspace cannot see legacy rows
    with pytest.raises(KeyError):
        repo.get("ep_legacy", workspace_id="ws-a")

    # Historical reads do not mutate the legacy schema.
    with sqlite3.connect(db_path) as conn:
        columns = {r[1] for r in conn.execute("PRAGMA table_info(episodes)")}
        assert "workspace_id" not in columns






# ── Global-state preference partitioning ────────────────────────────────


def test_preference_state_partitioned_by_workspace(tmp_path, monkeypatch):
    import app.repository as repo_mod

    monkeypatch.setattr(repo_mod, "_GLOBAL_STATE_FILE", tmp_path / "state.json")
    save_preference_state_payload({"disabled_signals": ["x"]}, workspace_id="ws-a")
    save_preference_state_payload({"disabled_signals": ["y"]}, workspace_id="ws-b")

    assert load_preference_state_payload(workspace_id="ws-a") == {
        "disabled_signals": ["x"]
    }
    assert load_preference_state_payload(workspace_id="ws-b") == {
        "disabled_signals": ["y"]
    }


def test_legacy_flat_state_only_visible_to_local(tmp_path, monkeypatch):
    import app.repository as repo_mod

    monkeypatch.setattr(repo_mod, "_GLOBAL_STATE_FILE", tmp_path / "legacy.json")
    repo_mod.save_global_state({"preference_state": {"disabled_signals": ["z"]}})

    assert load_preference_state_payload(workspace_id="local") == {
        "disabled_signals": ["z"]
    }
    assert load_preference_state_payload(workspace_id="ws-a") is None


def test_global_state_safely_initializes_when_file_missing(tmp_path, monkeypatch):
    import app.repository as repo_mod

    # The committed runtime file was removed from version control; the app
    # must not depend on a pre-existing data/global_state.json.
    missing = tmp_path / "does-not-exist" / "global_state.json"
    monkeypatch.setattr(repo_mod, "_GLOBAL_STATE_FILE", missing)

    assert repo_mod.load_global_state() == {}
    assert load_preference_state_payload(workspace_id="local") is None
    assert repo_mod.load_source_sync_statuses(workspace_id="local") == {}


# ── Request bodies can't forge user/workspace identity ──────────────────






# ── Creator profile scoping in the LLM prompt path ─────────────────────


def test_creator_profile_scoped_per_workspace(tmp_path):
    from app.creator_profile import (
        get_creator_profile,
        get_or_create_profile,
        upsert_creator_profile,
    )

    db = tmp_path / "profiles.sqlite"
    a = get_or_create_profile(db, workspace_id="ws-a")
    a.common_expressions = ["把“交付”挂嘴边"]
    upsert_creator_profile(a, db, workspace_id="ws-a")

    b = get_or_create_profile(db, workspace_id="ws-b")
    b.common_expressions = ["把“对齐”挂嘴边"]
    upsert_creator_profile(b, db, workspace_id="ws-b")

    assert get_creator_profile(db, workspace_id="ws-a").common_expressions == [
        "把“交付”挂嘴边"
    ]
    assert get_creator_profile(db, workspace_id="ws-b").common_expressions == [
        "把“对齐”挂嘴边"
    ]


def test_llm_prompt_profile_context_is_workspace_scoped(tmp_path):
    from app.creator_profile import get_or_create_profile, upsert_creator_profile
    from app.llm import DeepSeekScriptGenerator

    settings = Settings(
        deepseek_api_key="sk-test",
        database_path=str(tmp_path / "db.sqlite"),
    )
    a = get_or_create_profile(settings.database_path, workspace_id="ws-a")
    a.common_expressions = ["把“交付”挂嘴边"]
    upsert_creator_profile(a, settings.database_path, workspace_id="ws-a")

    b = get_or_create_profile(settings.database_path, workspace_id="ws-b")
    b.common_expressions = ["把“对齐”挂嘴边"]
    upsert_creator_profile(b, settings.database_path, workspace_id="ws-b")

    generator = DeepSeekScriptGenerator(settings)

    token = set_workspace_context("ws-a")
    try:
        prompt_a = generator._system_prompt()
    finally:
        reset_workspace_context(token)

    token = set_workspace_context("ws-b")
    try:
        prompt_b = generator._system_prompt()
    finally:
        reset_workspace_context(token)

    assert "把“交付”挂嘴边" in prompt_a
    assert "把“对齐”挂嘴边" not in prompt_a
    assert "把“对齐”挂嘴边" in prompt_b
    assert "把“交付”挂嘴边" not in prompt_b


# ── Fail-safe: auth enabled never silently reads the local workspace ───


def test_creator_profile_requires_context_when_auth_enabled(tmp_path):
    from app.creator_profile import get_creator_profile

    set_auth_enabled(True)
    try:
        with pytest.raises(WorkspaceContextRequiredError):
            get_creator_profile(str(tmp_path / "db.sqlite"))
    finally:
        set_auth_enabled(False)


def test_legacy_local_profile_only_visible_in_explicit_local_mode(tmp_path):
    from app.creator_profile import (
        get_creator_profile,
        get_or_create_profile,
        upsert_creator_profile,
    )
    from app.repository import LEGACY_WORKSPACE_ID

    db = tmp_path / "legacy.sqlite"
    local = get_or_create_profile(db, workspace_id=LEGACY_WORKSPACE_ID)
    local.common_expressions = ["本地画像"]
    upsert_creator_profile(local, db, workspace_id=LEGACY_WORKSPACE_ID)

    # Explicit local mode sees the legacy profile.
    assert get_creator_profile(db, workspace_id=LEGACY_WORKSPACE_ID).common_expressions == [
        "本地画像"
    ]

    # Another workspace never sees it.
    assert get_creator_profile(db, workspace_id="ws-a") is None

    # Auth-disabled local-compat mode (no context) still resolves local.
    set_auth_enabled(False)
    assert get_creator_profile(db).common_expressions == ["本地画像"]


def test_active_workspace_fails_safe_when_auth_enabled_and_no_context():
    set_auth_enabled(True)
    try:
        with pytest.raises(WorkspaceContextRequiredError):
            active_workspace_id()
    finally:
        set_auth_enabled(False)


def test_current_workspace_id_fails_safe_without_principal_when_auth_enabled(
    auth_ctx, monkeypatch
):
    from fastapi import Request

    _, settings, _, _ = auth_ctx
    monkeypatch.setattr(main_module, "settings", settings)
    set_auth_enabled(True)
    try:
        request = Request({"type": "http", "headers": []})
        with pytest.raises(WorkspaceContextRequiredError):
            main_module.current_workspace_id(request)
    finally:
        set_auth_enabled(False)




def test_authenticated_creator_profile_never_reads_local(auth_ctx, monkeypatch):
    """An authenticated request's creator profile must not inherit the
    reserved 'local' workspace's profile."""
    from app.creator_profile import get_or_create_profile, upsert_creator_profile

    ctx, settings, private_pem, _ = auth_ctx
    ctx.resolve_workspace_id = lambda user_id, access_token: "ws-a"
    monkeypatch.setattr(main_module, "auth_context", ctx)
    monkeypatch.setattr(main_module, "settings", settings)
    repo = EpisodeRepository(database_path=settings.database_path)
    monkeypatch.setattr(main_module, "repo", repo)
    set_auth_enabled(True)

    # Seed a distinctive profile in the reserved local workspace.
    local = get_or_create_profile(settings.database_path, workspace_id="local")
    local.common_expressions = ["本地专属口头禅"]
    upsert_creator_profile(local, settings.database_path, workspace_id="local")

    token = _sign_token("user-a", key=private_pem)
    client = TestClient(main_module.app)
    try:
        response = client.get(
            "/api/creator-profile",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 200
        body = response.json()
        assert "本地专属口头禅" not in body["common_expressions"]
    finally:
        set_auth_enabled(False)
