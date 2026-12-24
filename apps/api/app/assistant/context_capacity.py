"""Run Pi's capacity operations against the member's original conversation."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import datetime
from functools import partial

from app.assistant.failures import AssistantUnavailable
from app.assistant.runtime_checks import _pi_executable, runtime_node_path, sdk_module
from app.assistant.runtime_configuration import _agent_root, _configured_model
from app.assistant.runtime_context import prepare_runtime, session_identity
from app.assistant.runtime_paths import extension_path, runtime_bundle


def _runtime(settings, workspace_id, member_id, conversation_id):
    root = _agent_root(settings, workspace_id, read_only=True)
    session_id = str(session_identity(workspace_id, f'conversation:{conversation_id}', member_id))
    return root, root / 'runtimes' / session_id, session_id


def _command():
    pi = _pi_executable()
    path = runtime_node_path(pi, os.environ.get('PATH', ''))
    module = sdk_module(pi) if pi else None
    node = shutil.which('node', path=path)
    bridge = runtime_bundle(extension_path().absolute()) / 'host.mjs'
    if module is None or node is None or not bridge.is_file():
        raise AssistantUnavailable('暂时无法读取这段对话的容量。')
    return pi, path, module, [node, str(bridge)]


def _unpack(output, *types):
    for line in reversed(output.splitlines()):
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and value.get('type') in types:
            return value
    return {}


def inspect_capacity(settings, scope, *, model=None, before_entry_id=None):
    root, cwd, session_id = _runtime(settings, **scope)
    if not cwd.is_dir() or not (root / 'sessions').is_dir():
        return {}
    _, path, module, command = _command()
    payload = dict(capacityMode='inspect', modulePath=str(module), cwd=str(cwd),
                   sessionDir=str(root / 'sessions'), sessionId=session_id, measurementModel=model)
    if before_entry_id is not None:
        payload['contextBeforeEntryId'] = before_entry_id
    env = dict(PATH=path, PI_CODING_AGENT_DIR=str(cwd), PI_OFFLINE='1')
    if 'HOME' in os.environ:
        env['HOME'] = os.environ['HOME']
    try:
        result = subprocess.run(command, cwd=cwd, env=env, input=json.dumps(payload)+'\n',
                                capture_output=True, text=True, timeout=15, check=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise AssistantUnavailable('暂时无法读取这段对话的容量。') from exc
    snapshot = _unpack(result.stdout, 'diary_context_snapshot')
    if not snapshot:
        raise AssistantUnavailable('暂时无法读取这段对话的容量。')
    return {**snapshot, 'session_id': session_id}


def run_context_compaction(settings, scope, conversation, receipt, *, run_process, reserve_model, attempt_sink):
    root, cwd, session_id = _runtime(settings, **scope)
    pi, _, module, command = _command()
    base_url, model, secret = _configured_model(settings)
    context = receipt['request_context']
    if context['session_id'] != session_id or not cwd.is_dir():
        return {'outcome': 'failed', 'reason': 'history_changed'}
    _, env, _, _ = prepare_runtime(
        root=root, pi_executable=pi, base_url=base_url, model=model, key=secret,
        provider=settings.effective_llm_provider, environment=os.environ, workspace_id=scope['workspace_id'],
        session_key=f"conversation:{scope['conversation_id']}", caller_user_id=scope['member_id'],
        task_id=conversation['scope_id'] if conversation['scope_kind'] == 'task' else '', stage='', selected_refs=[],
        playhead_ms=None, authorization=None, cookie=None, local_member_token=None, material_selection=None,
        profile_reference=None, knowledge_reference=None, task_version=None, turn_id=receipt['turn_id'],
        creation_request=None, message='', tool_names='', host_business=True,
    )
    payload = dict(capacityMode='compact', modulePath=str(module), cwd=str(cwd), sessionDir=str(root / 'sessions'),
                   sessionId=session_id, contextBeforeEntryId=context['before_entry_id'],
                   modelId=model, modelProvider=settings.effective_llm_provider,
                   modelConnectionOrigin=settings.llm_connection_origin, tools=[], message='', systemPrompt='',
                   controlEnabled=True)
    if settings.llm_thinking_level is not None:
        payload['thinkingLevel'] = settings.llm_thinking_level
    try:
        result = run_process(command, message=json.dumps(payload)+'\n', env=env, cwd=cwd,
                             timeout_seconds=180, on_event=lambda event: None, turn_id=receipt['turn_id'],
                             attempt_sink=partial(attempt_sink, scope['workspace_id'], scope['member_id'],
                                                  scope['conversation_id'], receipt['turn_id']),
                             reserve_model=reserve_model)
    except AssistantUnavailable as exc:
        from app.assistant.failures import FAILURE_BUDGET_BLOCKED

        if exc.cause == FAILURE_BUDGET_BLOCKED:
            return {'outcome': 'failed', 'reason': 'not_allowed'}
        return {'outcome': 'unknown', 'reason': 'interrupted'}
    event = _unpack(result.stdout, 'diary_context_compacted', 'diary_context_not_compacted')
    if result.returncode == 0 and event.get('compaction_entry_id'):
        return {'outcome': 'completed', 'compaction_entry_id': event['compaction_entry_id']}
    if event.get('type') == 'diary_context_not_compacted':
        return {'outcome': 'failed', 'reason': event['reason']}
    return {'outcome': 'unknown', 'reason': 'interrupted'}


def recovered_compaction(receipt, snapshot):
    """Prove the native append happened while this request still owned the branch."""
    if not snapshot.get('compaction_entry_id') or not snapshot.get('compaction_at'):
        return False
    if snapshot.get('session_id') != receipt['request_context']['session_id']:
        return False
    if not receipt['attempts_accounted']:
        return False
    created = datetime.fromisoformat(receipt['created_at'])
    appended = datetime.fromisoformat(snapshot['compaction_at'])
    next_turn = receipt['next_turn_at']
    return created < appended and (next_turn is None or appended < datetime.fromisoformat(next_turn))
