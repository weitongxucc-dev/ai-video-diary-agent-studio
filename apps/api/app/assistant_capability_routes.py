"""Assistant command, runtime and business-tool capability HTTP; runtime checks and catalog remain shared owners."""
from json import JSONDecodeError

from fastapi import APIRouter, HTTPException, Request

from app.assistant.pi_model_catalog import model_metadata
from app.editing_resource_catalog import packaged_skill_resources
from app.workspace_settings import WorkspaceSecretStoreError, observe_workspace_connection


def _can_read_model_details(access, request: Request, workspace_id: str) -> bool:
    if access is None:
        return False
    try:
        access(request, workspace_id)
    except HTTPException as exc:
        if exc.status_code not in (403, 503):
            raise
        return False
    return True


def build_assistant_capability_router(
    *, workspace_for, member_for, checks_for, tools_for, observed_settings_for, llm_connection_access=None,
):
    router = APIRouter()

    @router.get('/api/assistant/capabilities')
    def assistant_capabilities(request: Request):
        workspace_id = workspace_for()(request)
        member_for()(request, workspace_id)
        pi_check = next((check for check in checks_for()() if check['id'] == 'pi'))
        # An unreadable model snapshot must not disable local session commands.
        model_info = {}
        try:
            ws, revision = observe_workspace_connection(workspace_id, observed_settings_for)
        except (OSError, UnicodeDecodeError, JSONDecodeError, WorkspaceSecretStoreError):
            model_info['default_llm'] = None
        else:
            if ws.llm_provider or ws.llm_configured:
                provider = ws.effective_llm_provider
                default_llm = {'provider': provider, 'thinking_level': ws.llm_thinking_level}
                if _can_read_model_details(llm_connection_access, request, workspace_id):
                    model = ws.effective_llm_model
                    metadata = model_metadata(provider, ws.effective_llm_base_url, model)
                    default_llm.update(model=model, name=metadata['name'], thinking_levels=metadata['thinking_levels'],
                                       configured=ws.llm_configured)
                    key_status = ws.effective_llm_api_key_status
                    if (revision and model and ws.effective_llm_base_url and pi_check['status'] == 'ready'
                            and (key_status in ('present', 'unknown')
                                 or (key_status == 'missing' and ws.llm_allows_anonymous_local))):
                        default_llm.update(connection_id='default', revision=revision)
                model_info['default_llm'] = default_llm
        try:
            resources = packaged_skill_resources()
        except (OSError, ValueError):
            # The catalog uses ValueError for invalid manifests and resource records.
            skills = {'available': False, 'names': [], 'reason': '制作方法暂时无法读取，请更新安装后重试。'}
        else:
            names = sorted({item.name for item in resources if item.status == 'connected'
                            and 'read_creation_skill' in item.entrypoints
                            and item.runtime_requirements.get('skill_version')})
            available = pi_check['status'] == 'ready' and bool(names)
            skills = {'available': available, 'names': names,
                      'reason': ('创作技能在任务需要时加载；具体制作能力仍依赖已连接模型和媒体工具。'
                                 if available else '当前无法使用创作技能。')}
        return {
            'application_commands': ['/new', '/name <名称>', '/resume <会话ID>', '/help'],
            'runtime': {'owner': 'pi-coding-agent-sdk', 'version': pi_check['version'], 'status': pi_check['status'], 'reason': pi_check['reason']},
            'pi_tui_commands': {'available': False, 'commands': [], 'reason': '请使用本产品的会话命令；终端专用命令不在此运行。'},
            'extension_commands': {'available': False, 'commands': [], 'reason': '创作工具由助手按任务调用。'},
            'skills': skills,
            'prompt_templates': {'available': pi_check['status'] == 'ready', 'names': ['review-result'], 'reason': '结果回读模板由创作流程按需使用。'},
            'business_tools': {scope: list(tools) for scope, tools in tools_for().items()},
            **model_info,
        }
    return router
