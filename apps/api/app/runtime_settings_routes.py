"""Runtime settings and onboarding HTTP; original persistence and reload lifecycle remain host-owned."""
from typing import Any, Literal
from fastapi import APIRouter
import os
from fastapi import Body, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError
from app.local_members import LocalMembersError
from app.llm_connections import (
    LlmConnectionSelectionError, list_llm_connection_models as read_connection_model_directory,
    list_llm_connections, update_llm_connection,
)
from app.auth import OnboardingStateError
from app.device_accounts import DeviceAccountError
from app.model_installer import ModelInstallError
from app.repository import LEGACY_WORKSPACE_ID
from app.runtime_settings import (
    LLM_KEY_DELETE_ACTION, LlmConnectionChanged, LlmConnectionKeyRequired, RuntimeSettingsSaveError,
    checked_runtime_settings_payload, require_connection_revision, runtime_model_changes_requested,
)
from app.config import StorageConfigurationError
from app.workspace_settings import (
    WorkspaceCredentialRecoveryRequired, WorkspaceSecretStoreError, pending_workspace_credential_recovery,
    WorkspaceConnectionsReadOnly, observe_workspace_connection, read_only_workspace_config_enabled,
    require_workspace_connections_writable,
)
from app.workspace_restore_state import WorkspaceRestoreActivationRequired
from app.schemas import OnboardingCompletionResponse, RuntimeHealthResponse, RuntimeSettingsResponse, RuntimeSettingsUpdateRequest, SetupPreflightResponse

class LlmConnectionModel(BaseModel):
    id: str
    name: str | None
    thinking_levels: list[str]


class LlmConnection(BaseModel):
    connection_id: str
    provider: str
    base_url: str
    model: str
    revision: str
    configured: bool | None
    thinking_levels: list[str]
    models: list[LlmConnectionModel]
    directory_available: bool


class LlmConnectionsResponse(BaseModel):
    items: list[LlmConnection]


class LlmConnectionUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,39}$")
    model: str | None = None
    additional_models: list[str] | None = Field(default=None, max_length=32)
    base_url: str | None = None
    api_key: SecretStr | None = Field(default=None, max_length=512)
    expected_revision: str | None
    action: Literal["save", "delete"]


class LlmConnectionModelsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connection_id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,39}$")
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    model: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,255}$")


class LlmConnectionModelsResponse(BaseModel):
    models: list[str]
    connection_id: str
    revision: str


def build_runtime_settings_router(*, workspace_for, settings_for, auth_for, complete_local_onboarding, workspace_settings_for, health_for, setup_for, storage_preflight_for, local_host_for, device_values_for, env_updates_for, settings_type_for, validate_storage_for, catalog_builder_for, installer_for, reload_lock_for, reload_allowed_for, prepare_reload_for, quiesce_for, save_for, activate_for, env_path_for, route_names, llm_connection_access=None, device_accounts_for=None) -> APIRouter:
    router = APIRouter()

    def require_trial_local_workspace(workspace_id: str) -> None:
        if read_only_workspace_config_enabled() and (auth_for().enabled or workspace_id != LEGACY_WORKSPACE_ID):
            raise HTTPException(403, "试用连接仅能在本机工作区使用。")

    def require_connection_access(request: Request, workspace_id: str) -> None:
        if llm_connection_access is None:
            raise HTTPException(403, "当前成员尚未获得此文字服务的使用权限。")
        llm_connection_access(request, workspace_id)

    def reject_trial_model_write() -> None:
        try:
            require_workspace_connections_writable()
        except WorkspaceConnectionsReadOnly as exc:
            raise HTTPException(403, {"error": exc.code, "message": str(exc)}) from exc

    @router.get('/api/runtime/health', response_model=RuntimeHealthResponse)
    def get_runtime_health(request: Request) -> RuntimeHealthResponse:
        workspace_id = workspace_for()(request)
        return RuntimeHealthResponse.model_validate(health_for()(workspace_settings_for()(workspace_id), workspace_id))

    @router.get('/api/setup/preflight', response_model=SetupPreflightResponse)
    def get_setup_preflight(scope: Literal["workspace", "all"] = "all") -> SetupPreflightResponse:
        """Run a native setup preflight and return a stable consumable structure.

    Returns overall ready|blocked with per-check details including
    status, summary, impact, repair_action, and optional settings_target.
    Never leaks secrets or absolute sensitive content.
    """
        check = storage_preflight_for() if scope == "workspace" else setup_for()
        return SetupPreflightResponse.model_validate(check(settings_for()))

    @router.post('/api/onboarding/complete', response_model=OnboardingCompletionResponse)
    def complete_onboarding(request: Request) -> OnboardingCompletionResponse:
        """Initialize the trusted workspace after its minimum storage check."""
        principal = getattr(request.state, 'principal', None)
        if auth_for().enabled and (principal is None or not principal.user_id or (not principal.workspace_id)):
            raise HTTPException(status_code=403, detail='workspace context is required')
        preflight = storage_preflight_for()(settings_for())
        if preflight.get('overall') != 'ready':
            raise HTTPException(status_code=409, detail='workspace storage is not ready')
        if not auth_for().enabled:
            try:
                complete_local_onboarding(request)
            except LocalMembersError as exc:
                raise HTTPException(status_code=401, detail=str(exc)) from exc
            return OnboardingCompletionResponse(workspace_id=LEGACY_WORKSPACE_ID, completed=True)
        try:
            binding = getattr(request.state, "desktop_binding", None) or getattr(request.state, "companion_identity", None)
            if binding is not None:
                device_accounts_for().complete_onboarding(principal)
            else:
                auth_for().complete_onboarding(principal.user_id, principal.workspace_id, principal.access_token or '')
        except DeviceAccountError as exc:
            if exc.kind == 'forbidden':
                raise HTTPException(403, '此账号无法继续使用这台电脑。') from exc
            raise HTTPException(503, '暂时无法确认工作区是否就绪，请重新检查。') from exc
        except OnboardingStateError as exc:
            raise HTTPException(status_code=503, detail='unable to persist onboarding state') from exc
        return OnboardingCompletionResponse(workspace_id=principal.workspace_id, completed=True)

    def runtime_settings_response(workspace_id: str) -> RuntimeSettingsResponse:
        require_trial_local_workspace(workspace_id)
        try:
            observed, revision = observe_workspace_connection(workspace_id, workspace_settings_for())
        except WorkspaceSecretStoreError as exc:
            raise HTTPException(503, str(exc)) from exc
        recovery_required = None if revision is None else (
            observed.llm_service_status(workspace_id)["cause"] == WorkspaceCredentialRecoveryRequired.code
        )
        view = observed.safe_runtime_settings(workspace_id)
        if recovery_required:
            view["status"]["llm"]["configured"] = False
        return RuntimeSettingsResponse.model_validate({
            **view, "connection_revision": revision, "connection_recovery_required": recovery_required,
        })

    @router.get('/api/settings/runtime', response_model=RuntimeSettingsResponse)
    def get_runtime_settings(request: Request) -> RuntimeSettingsResponse:
        workspace_id = workspace_for()(request)
        return runtime_settings_response(workspace_id)

    @router.post('/api/settings/runtime', response_model=RuntimeSettingsResponse)
    def update_runtime_settings(request: Request, payload: RuntimeSettingsUpdateRequest) -> RuntimeSettingsResponse:
        client_host = request.client.host if request.client else None
        if not local_host_for()(client_host):
            raise HTTPException(status_code=403, detail='runtime settings can only be updated from a local client')
        workspace_id = workspace_for()(request)
        submitted = payload.model_dump()
        if read_only_workspace_config_enabled() and runtime_model_changes_requested(submitted):
            require_connection_access(request, workspace_id)
            reject_trial_model_write()
        try:
            with reload_lock_for():
                if payload.llm_key_action == LLM_KEY_DELETE_ACTION and not payload.expected_connection_revision:
                    raise LlmConnectionChanged("请重新读取连接，核对后再移除密钥。")
                require_connection_revision(workspace_id, payload.expected_connection_revision)
                reload_allowed_for()()
                submitted = checked_runtime_settings_payload(workspace_id, settings_for(), submitted)
                device_values = device_values_for()(submitted)
                prospective_environment = {**os.environ, **env_updates_for()(device_values)}
                prospective_settings = settings_type_for().from_env(prospective_environment)
                validate_storage_for()(prospective_settings, submitted)
                candidate_catalog = catalog_builder_for()(prospective_settings)
                with installer_for().guard_catalog_update(candidate_catalog):
                    prepared = prepare_reload_for()(prospective_settings)
                    with quiesce_for()() as drivers:
                        changed = save_for()(workspace_id, env_path_for(), submitted)
                        if changed:
                            try:
                                activate_for()(prepared, drivers)
                            except Exception as exc:
                                raise HTTPException(status_code=503, detail='配置已保存，运行重载失败；请检查运行状态。') from exc
        except LlmConnectionChanged as exc:
            raise HTTPException(status_code=409, detail={"error": "llm_connection_changed", "message": str(exc)}) from exc
        except LlmConnectionKeyRequired as exc:
            raise HTTPException(status_code=409, detail={"error": "llm_connection_key_required", "message": str(exc)}) from exc
        except WorkspaceCredentialRecoveryRequired as exc:
            raise HTTPException(status_code=409, detail={"error": exc.code, "message": str(exc)}) from exc
        except RuntimeSettingsSaveError as exc:
            if pending_workspace_credential_recovery(workspace_id):
                recovery = WorkspaceCredentialRecoveryRequired()
                raise HTTPException(status_code=503, detail={"error": recovery.code, "message": str(recovery)}) from exc
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except WorkspaceSecretStoreError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except ModelInstallError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (StorageConfigurationError, WorkspaceRestoreActivationRequired) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return runtime_settings_response(workspace_id)

    def llm_connections_workspace(request: Request) -> str:
        workspace_id = workspace_for()(request)
        require_connection_access(request, workspace_id)
        require_trial_local_workspace(workspace_id)
        return workspace_id

    @router.get("/api/settings/llm-connections", response_model=LlmConnectionsResponse)
    def get_llm_connections(request: Request) -> LlmConnectionsResponse:
        workspace_id = llm_connections_workspace(request)
        try:
            items = list_llm_connections(workspace_id)
        except LlmConnectionSelectionError as exc:
            raise HTTPException(exc.status_code, {"error": exc.code, "message": exc.message}) from exc
        except WorkspaceSecretStoreError as exc:
            raise HTTPException(503, str(exc)) from exc
        return LlmConnectionsResponse(items=items)

    @router.post(
        "/api/settings/llm-connections", response_model=LlmConnectionsResponse,
        openapi_extra={"requestBody": {"content": {"application/json": {"schema": LlmConnectionUpdateRequest.model_json_schema()}}}},
    )
    def update_llm_connections(request: Request, data: Any = Body()) -> LlmConnectionsResponse:
        if not local_host_for()(request.client.host if request.client else None):
            raise HTTPException(403, "请在这台电脑上更新文字服务连接。")
        workspace_id = llm_connections_workspace(request)
        reject_trial_model_write()
        try:
            payload = LlmConnectionUpdateRequest.model_validate(data)
        except ValidationError:
            # The validation payload may include a submitted credential.
            raise HTTPException(422, "无法识别此连接设置，请核对服务商和操作后重试。") from None
        try:
            items = update_llm_connection(
                workspace_id, payload.provider, model=payload.model, base_url=payload.base_url,
                api_key=payload.api_key.get_secret_value() if payload.api_key else None,
                expected_revision=payload.expected_revision, action=payload.action, additional_models=payload.additional_models,
            )
        except LlmConnectionSelectionError as exc:
            raise HTTPException(exc.status_code, {"error": exc.code, "message": exc.message}) from exc
        return LlmConnectionsResponse(items=items)

    @router.post(
        "/api/settings/llm-connections/models", response_model=LlmConnectionModelsResponse,
        openapi_extra={"requestBody": {"content": {"application/json": {"schema": LlmConnectionModelsRequest.model_json_schema()}}}},
    )
    def list_llm_connection_models(request: Request, data: Any = Body()) -> LlmConnectionModelsResponse:
        if not local_host_for()(request.client.host if request.client else None):
            raise HTTPException(403, "请在这台电脑上核对文字服务连接。")
        workspace_id = llm_connections_workspace(request)
        try:
            payload = LlmConnectionModelsRequest.model_validate(data)
        except ValidationError:
            raise HTTPException(422, "无法核对这项连接，请重新选择。") from None
        try:
            directory = read_connection_model_directory(workspace_id, payload.model_dump())
        except LlmConnectionSelectionError as exc:
            raise HTTPException(exc.status_code, {"error": exc.code, "message": exc.message}) from exc
        if llm_connections_workspace(request) != workspace_id:
            raise HTTPException(403, "工作区已切换，请重新选择连接。")
        return LlmConnectionModelsResponse(**directory)

    @router.get('/api/is_setup')
    async def is_setup():
        """Check whether the minimum backend configuration is ready."""
        current_settings = settings_type_for().from_env()
        preflight = setup_for()(current_settings)
        missing = [str(check['id']) for check in preflight['checks'] if check['status'] in {'missing', 'invalid'} and check['required']]
        configured = preflight['overall'] == 'ready'
        return {'configured': configured, 'missing': missing, 'next_step': '/welcome' if missing else ''}
    router.routes = [route for route in router.routes if route.name in route_names]
    return router
