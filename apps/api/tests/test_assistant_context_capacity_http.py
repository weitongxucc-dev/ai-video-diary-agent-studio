import json
import socket
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, HTTPException

from app.assistant.context_capacity_routes import build_context_capacity_router
from app.assistant.conversation_routes import ConversationHTTPAdapter, build_conversation_router
from app.assistant.model_budget import model_connection_identity
from app.assistant.runtime_checks import _pi_executable, sdk_module
from app.assistant.runtime_configuration import _agent_root
from app.assistant.runtime_context import session_identity
from app.assistant_pi import _run_pi_streaming, _session_control, run_plan_turn
from app.config import Settings
from app.conversation_repository import ConversationRepository
from app.llm_connections import resolve_llm_connection
from app.production import ProductionRepository
from app.workspace_settings import (
    observed_workspace_settings, save_workspace_config, save_workspace_secret, workspace_config_root,
    workspace_connection_revision, workspace_settings,
)


MODEL = 'deepseek-v4-pro'
ENDPOINT = 'https://api.deepseek.com'


@contextmanager
def serve(app):
    listener = socket.socket()
    listener.bind(('127.0.0.1', 0))
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, lifespan='off', log_level='warning', access_log=False))
    thread = threading.Thread(target=server.run, kwargs={'sockets': [listener]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 5
        while not server.started:
            assert thread.is_alive() and time.monotonic() < deadline
            time.sleep(.01)
        yield f'http://127.0.0.1:{port}'
    finally:
        server.should_exit = True
        thread.join(6)
        listener.close()


def native_history(module, cwd, session_dir, session_id, transcript=None):
    script = '''
const { SessionManager } = await import(process.argv[1]);
const manager = process.argv[5]
  ? SessionManager.open(process.argv[5], process.argv[3], process.argv[2])
  : SessionManager.create(process.argv[2], process.argv[3], {id: process.argv[4]});
const model = 'deepseek-v4-pro', usage = {input: 42000, output: 2, cacheRead: 0, cacheWrite: 0, totalTokens: 42002};
const user = text => manager.appendMessage({role: 'user', content: text, timestamp: Date.now()});
const reply = text => manager.appendMessage({role: 'assistant', content: [{type: 'text', text}],
  api: 'openai-completions', provider: 'ai-video-diary', model, usage, stopReason: 'stop', timestamp: Date.now()});
manager.appendModelChange('ai-video-diary', model);
manager.appendThinkingLevelChange('off');
user('First synthetic question'); reply('First synthetic answer');
user('Second synthetic question'); reply('Synthetic history paragraph. '.repeat(10000));
console.log(JSON.stringify({path: manager.getSessionFile(), source: manager.getLeafId()}));
'''
    return json.loads(subprocess.check_output(['node', '--input-type=module', '-e', script, str(module), str(cwd),
                                               str(session_dir), session_id, str(transcript) if transcript else ''],
                                              text=True))


@pytest.mark.parametrize('revoke_after_first', [False, True])
def test_context_capacity_with_native_split_and_owned_ledger(tmp_path, monkeypatch, workspace_secrets_tool_double,
                                                            revoke_after_first):
    pi = _pi_executable()
    module = sdk_module(pi) if pi else None
    if module is None:
        pytest.skip('Pi 1.10.0 is required for the offline capacity integration')
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('AI_VIDEO_DIARY_PI_EXECUTABLE', pi)
    database = str(tmp_path / 'scope.db')
    rate = dict(provider='deepseek', model=MODEL, base_url=ENDPOINT,
                input_micros_per_million=20, output_micros_per_million=30)
    base_settings = Settings(database_path=database, model_root_path=str(tmp_path / 'models'),
                             llm_goal_budget=json.dumps(dict(currency='USD', limit_micros=1000,
                                                             limit_tokens=10_000_000, rates=[rate])))
    ProductionRepository(database, tmp_path / 'media')
    repo = ConversationRepository(database)
    member = 'member'
    workspace = 'local'
    default_config = dict(llm_provider='deepseek', llm_base_url=ENDPOINT, llm_model=MODEL,
                          llm_api_key_provider='deepseek')
    save_workspace_config(workspace, default_config)
    save_workspace_secret(workspace, 'llm_api_key', 'offline-fixture')
    settings = workspace_settings(workspace, base_settings).settings

    def default_binding(provider='deepseek', model=MODEL):
        return dict(connection_id='default', revision=workspace_connection_revision(workspace),
                    provider=provider, model=model)

    def measure(url, selection):
        return client.get(url, params={'binding': json.dumps(selection)})
    chat = repo.current_or_create(workspace, member, 'home', '')
    empty = repo.current_or_create(workspace, member, 'material', 'empty')
    path = f"/api/assistant/conversations/{chat['id']}"
    scope = dict(workspace_id=workspace, member_id=member, conversation_id=chat['id'])
    authorizations = []
    requests = []
    first_transport = threading.Event()
    allow_reply = threading.Event()

    class Provider(BaseHTTPRequestHandler):
        def do_POST(self):
            if self.path.startswith('/v1/'):
                assert self.headers.get('Authorization') is None
            requests.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
            first_transport.set()
            assert allow_reply.wait(8)
            usage = dict(prompt_tokens=5, completion_tokens=2, total_tokens=7,
                         prompt_tokens_details=dict(cached_tokens=0, cache_write_tokens=0))
            chunk = dict(id='fixture', model=MODEL, choices=[dict(index=0, delta=dict(role='assistant', content='Synthetic summary.'),
                                                                          finish_reason='stop')], usage=usage)
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('X-Request-Id', f'request-{len(requests)}')
            self.end_headers()
            self.wfile.write(f'data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n'.encode())

        def log_message(self, *_args):
            pass

    provider = ThreadingHTTPServer(('127.0.0.1', 0), Provider)
    provider_thread = threading.Thread(target=provider.serve_forever, daemon=True)
    provider_thread.start()
    preload = tmp_path / 'offline-provider.mjs'
    preload.write_text(f'''
const original = globalThis.fetch;
globalThis.fetch = (request, options) => {{
  const url = new URL(typeof request === 'string' ? request : request.url ?? request.href);
  if (url.hostname === '127.0.0.1' && url.port === process.env.API_PORT && url.pathname === '/api/assistant/memory') {{
    return original(request, options);
  }}
  if (url.origin === 'http://127.0.0.1:{provider.server_port}') return original(request, options);
  if (url.origin !== {json.dumps(ENDPOINT)}) throw new Error('Unexpected network request');
  return original(`http://127.0.0.1:{provider.server_port}${{url.pathname}}${{url.search}}`, options);
}};
''')
    monkeypatch.setenv('NODE_OPTIONS', f'--import={preload.as_uri()}')

    def owned(request, conversation_id):
        member_id = request.headers.get('X-Test-Member', member)
        row = repo.get(conversation_id, workspace, member_id)
        if row is None:
            raise HTTPException(404)
        return workspace, member_id, row

    def require_actor(_request, _workspace):
        authorizations.append(len(requests))

    def require_connection_access(request, _workspace):
        if request.headers.get('X-Test-Hide-Model') == 'yes' or (revoke_after_first and requests and allow_reply.is_set()):
            raise HTTPException(403)

    app = FastAPI()

    @app.get('/api/assistant/memory')
    def fixture_member_memory():
        return dict(id=None, revision=0, common_expressions=[], banned_words=[], style_preferences={})

    app.include_router(build_context_capacity_router(
        run_pi_streaming=_run_pi_streaming, session_control=_session_control,
        conversations_for=lambda: repo, owned_conversation=owned, validate_scope=lambda *_: None,
        task_access=lambda *_args, **_kwargs: None, require_actor=require_actor,
        observed_settings_for=lambda workspace_id: observed_workspace_settings(workspace_id, base_settings),
        settings_for=lambda _: settings, local_settings_for=lambda: base_settings,
        connection_access=require_connection_access,
        selected_settings_for=lambda workspace_id, selection: resolve_llm_connection(workspace_id, selection, base_settings),
    ))

    adapter = ConversationHTTPAdapter(
        conversations_for=lambda: repo, workspace_for=lambda _: workspace,
        member_for=lambda request, _: request.headers.get('X-Test-Member', member),
        validate_scope=lambda *_: None, owned_conversation=owned, clean_text=lambda text, _: text,
        validate_reference=None, recover_request=None, require_actor=require_actor,
        segment_for=None, restore_for=None, input_context=None, preflight=None, render_plan=None,
    )
    app.include_router(build_conversation_router(lambda: adapter))

    root = _agent_root(settings, workspace)
    session_id = str(session_identity(workspace, f"conversation:{chat['id']}", member))
    cwd = root / 'runtimes' / session_id
    cwd.mkdir(parents=True)
    native = native_history(module, cwd, root / 'sessions', session_id)
    transcript = Path(native['path'])
    initial_contents = transcript.read_bytes()
    draft = repo.save_draft(chat['id'], workspace, member, 'Synthetic question', chat['draft_version'])
    original, created = repo.create_turn_idempotent(chat['id'], workspace, member, 'Synthetic question',
                                                   str(uuid4()), draft['draft_version'])
    assert created
    original_turn = original['id']
    repo.finish_turn(original_turn, 'completed', 'Synthetic answer', {'session_id': session_id})
    latest = repo.get(chat['id'], workspace, member)
    kept_draft = repo.save_draft(chat['id'], workspace, member, 'Unsent draft', latest['draft_version'])
    try:
        with serve(app) as url, httpx.Client(base_url=url, timeout=25) as client:
            monkeypatch.setenv('API_PORT', str(urlsplit(url).port))
            other = client.get(f"/api/assistant/conversations/{empty['id']}/context").json()
            assert other == dict(usage=None, busy=False, can_compact=False, compaction=None)
            assert len(list((root / 'sessions').glob('*.jsonl'))) == 1
            assert client.get(path+'/context', headers={'X-Test-Member': 'other'}).status_code == 404
            post = path+'/context/compactions'
            legacy = client.get(path+'/context').json()
            assert legacy['usage'] is None and legacy['can_compact'] is False
            assert client.post(post, json={'request_id': str(uuid4())}).status_code == 409
            assert not requests
            authorizations.clear()
            with repo._connect() as conn:
                conn.execute("UPDATE assistant_conversation_turns SET result_json=json_set(result_json,"
                             "'$.context_source_entry_id',?,'$.context_source_connection',?) WHERE id=?",
                             (native['source'], model_connection_identity('deepseek', ENDPOINT, None), original_turn))
            context = path+'/context'
            limited = {'X-Test-Hide-Model': 'yes'}
            before = client.get(context, headers=limited)
            assert before.status_code == 200, before.text
            assert before.json()['usage']['tokens'] == 42002
            assert before.json()['usage']['context_window'] > 42002
            assert before.json()['can_compact'] is False
            binding = default_binding()
            assert measure(context, binding).json()['can_compact'] is True
            assert measure(context, {**binding, 'thinking_level': 'off'}).json()['can_compact'] is True
            denied = str(uuid4())
            assert client.get(context, headers=limited, params={'binding': json.dumps(binding)}).status_code == 403
            assert client.post(post, headers=limited, json=dict(request_id=denied, binding=binding)).status_code == 403
            assert client.get(post+'/'+denied, headers=limited).status_code == 404
            assert transcript.read_bytes() == initial_contents

            save_workspace_config(workspace, {**default_config, 'llm_model': 'deepseek-flash'})
            assert client.get(context).json()['usage'] is None
            assert measure(context, binding).json()['binding_unavailable'] is True
            stale = str(uuid4())
            refused = client.post(post, json=dict(request_id=stale, binding=binding))
            assert refused.status_code == 409 and refused.json()['detail']['submission_effect'] == 'not_submitted'
            assert client.get(post+'/'+stale).status_code == 404
            assert client.post(post, json={'request_id': str(uuid4())}).status_code == 409
            local_endpoint = f'http://127.0.0.1:{provider.server_port}/v1'
            save_workspace_config(workspace, dict(llm_provider='lmstudio', llm_model=MODEL, llm_base_url=local_endpoint))
            changed_provider = str(uuid4())
            assert client.post(post, json=dict(request_id=changed_provider, binding=binding)).status_code == 409
            assert client.get(post+'/'+changed_provider).status_code == 404
            assert not requests and transcript.read_bytes() == initial_contents
            save_workspace_config(workspace, default_config)
            binding = default_binding()
            assert measure(context, binding).json()['can_compact'] is True
            authorizations.clear()
            request_id = str(uuid4())
            with ThreadPoolExecutor() as pool:
                pending = pool.submit(client.post, post, json=dict(request_id=request_id, binding=binding))
                try:
                    assert first_transport.wait(10), pending.result(timeout=1).text
                    assert client.get(context).json()['busy'] is True
                    assert client.post(post, json={'request_id': request_id}).json()['status'] == 'running'
                    assert client.post(post, json=dict(request_id=str(uuid4()), binding=binding)).status_code == 409
                finally:
                    allow_reply.set()
                result = pending.result()
            assert result.status_code == 200, result.text
            assert result.json()['status'] == ('failed' if revoke_after_first else 'completed'), result.text
            assert len(requests) == (1 if revoke_after_first else 2)
            assert authorizations == [0, 0, 1, 1]
            attempts = repo.read_context_compaction(**scope, request_id=request_id)['result']['model_attempts']
            with repo._connect() as conn:
                holds = conn.execute('SELECT goal_id,accounted_tokens FROM assistant_model_reservations').fetchall()
            assert len(attempts) == len(holds) == len(requests)
            assert all(hold['goal_id'] == original_turn and hold['accounted_tokens'] == 7 for hold in holds)
            today = kept_draft['updated_at'][:10]
            report = client.get('/api/assistant/usage', params=dict(start=today, end=today, group_by='conversation'))
            assert report.status_code == 200, report.text
            group, = report.json()['groups']
            assert group['attempts'] == len(requests)
            assert group['tokens']['totalTokens'] == 7 * len(requests)
            assert all(row['budget']['accounted_tokens'] == 7 for row in report.json()['details'] if row['id'])
            conversation = client.get(path).json()
            assert conversation['draft_text'] == kept_draft['draft_text']
            assert conversation['draft_version'] == kept_draft['draft_version']
            public_history = conversation['turns']
            assert len(public_history) == 1
            assert 'context_source_entry_id' not in public_history[0]['result']
            assert 'context_source_connection' not in public_history[0]['result']
            assert client.get(path+'/requests/'+request_id).status_code == 404
            assert client.post(post, json={'request_id': request_id}).json() == result.json()
            if revoke_after_first:
                assert transcript.read_bytes() == initial_contents
                receipt = repo.read_context_compaction(**scope, request_id=request_id)
                with repo._connect() as conn:
                    conn.execute("UPDATE assistant_conversation_turns SET status='running',"
                                 "result_json=json_set(result_json,'$.outcome','running') WHERE id=?", (receipt['turn_id'],))
                repo.fail_interrupted_turns()
                revoke_after_first = False
                still_pending = measure(context, binding).json()
                assert still_pending['compaction']['status'] == 'unknown' and not still_pending['can_compact']
                duplicate = str(uuid4())
                assert client.post(post, json=dict(request_id=duplicate, binding=binding)).status_code == 409
                assert client.get(post+'/'+duplicate).status_code == 404 and len(requests) == 1

                reply, created = repo.create_turn_idempotent(chat['id'], workspace, member, kept_draft['draft_text'],
                                                             str(uuid4()), kept_draft['draft_version'])
                assert created
                new_source = native_history(module, cwd, root/'sessions', session_id, transcript)['source']
                assert new_source != native['source']
                repo.finish_turn(reply['id'], 'completed', 'New synthetic answer', dict(
                    session_id=session_id, context_source_entry_id=new_source,
                    context_source_connection=model_connection_identity('deepseek', ENDPOINT, 'default')))
                with httpx.Client(base_url=url, timeout=25) as reopened:
                    fresh = reopened.get(context, params={'binding': json.dumps(binding)}).json()
                    assert fresh['can_compact'] is True and fresh['compaction']['request_id'] == request_id
                    next_id = str(uuid4())
                    result = reopened.post(post, json=dict(request_id=next_id, binding=binding))
                    assert result.status_code == 200 and result.json()['status'] == 'completed', result.text
                    assert reopened.get(post).json()['request_id'] == next_id
                    assert reopened.get(post+'/'+request_id).json()['status'] == 'unknown'
            else:
                assert client.get(path+'/context').json()['usage'] is None
                entries = [json.loads(line) for line in transcript.read_text().splitlines()]
                assert [entry['type'] for entry in entries].count('compaction') == 1
                receipt = repo.read_context_compaction(**scope, request_id=request_id)
                with repo._connect() as conn:
                    # Recreate the durable boundary after Pi saved the summary and before the HTTP receipt settled.
                    conn.execute("UPDATE assistant_conversation_turns SET status='running',"
                                 "result_json=json_set(result_json,'$.outcome','running','$.compaction_entry_id',NULL) WHERE id=?",
                                 (receipt['turn_id'],))
                repo.fail_interrupted_turns()
                config_root = workspace_config_root()
                detached = config_root.with_name(config_root.name + '-detached')
                monkeypatch.setenv('AI_VIDEO_DIARY_READ_ONLY_WORKSPACE_CONFIG_ROOT', str(config_root))
                config_root.rename(detached)
                try:
                    assert client.get(post, headers={'X-Test-Member': 'other'}).status_code == 404
                    recovered = dict(request_id=request_id, status='completed')
                    assert client.get(post).json() == recovered
                    assert client.get(post+'/'+request_id).json() == recovered
                    assert client.post(post, json={'request_id': request_id}).json() == recovered
                    unavailable = measure(context, binding).json()
                    assert unavailable == dict(usage=None, busy=False, can_compact=False,
                                               binding_unavailable=True, compaction=recovered)
                    rejected = str(uuid4())
                    refusal = client.post(post, json=dict(request_id=rejected, binding=binding))
                    assert refusal.status_code == 503 and refusal.json()['detail']['submission_effect'] == 'not_submitted'
                    assert client.get(post+'/'+rejected).status_code == 404
                    assert len(requests) == 2
                finally:
                    detached.rename(config_root)
                restored = measure(context, default_binding()).json()
                assert 'binding_unavailable' not in restored and restored['compaction'] == recovered
                monkeypatch.delenv('AI_VIDEO_DIARY_READ_ONLY_WORKSPACE_CONFIG_ROOT')
                # The first effective ordinary reply after the native summary supplies a fresh reading.
                turn, created = repo.create_turn_idempotent(chat['id'], workspace, member, kept_draft['draft_text'],
                                                           str(uuid4()), kept_draft['draft_version'])
                assert created
                answer, preview = run_plan_turn(settings, workspace_id=workspace, caller_user_id=member,
                                                conversation_id=chat['id'], message=kept_draft['draft_text'],
                                                turn_id=turn['id'])
                assert preview and preview['context_source_entry_id'] != native['source']
                repo.finish_turn(turn['id'], 'completed', answer, preview)
                assert client.get(path+'/context').json()['usage']['tokens'] == 7
                assert len(requests) == 3

                # An anonymous loopback model with one genuine reply has a source,
                # but Pi retains the entire short branch and cannot compact it.
                save_workspace_config(workspace, dict(llm_provider='lmstudio', llm_model=MODEL, llm_base_url=local_endpoint))
                settings = workspace_settings(workspace, base_settings).settings
                local_binding = default_binding('lmstudio')
                short = repo.create(workspace, member, 'home', '', 'Short conversation')
                text = 'A short question'
                draft = repo.save_draft(short['id'], workspace, member, text, short['draft_version'])
                turn, created = repo.create_turn_idempotent(short['id'], workspace, member, text,
                                                           str(uuid4()), draft['draft_version'])
                assert created
                answer, preview = run_plan_turn(settings, workspace_id=workspace, caller_user_id=member,
                                                conversation_id=short['id'], message=text, turn_id=turn['id'])
                short_session = preview['session_id']
                assert preview.get('context_source_entry_id') and preview.get('context_source_connection')
                repo.finish_turn(turn['id'], 'completed', answer, preview)
                short_path = f"/api/assistant/conversations/{short['id']}/context"
                short_scope = {**scope, 'conversation_id': short['id']}
                short_transcript, = (root / 'sessions').glob(f'*_{short_session}.jsonl')
                initial = short_transcript.read_bytes()
                assert len(requests) == 4
                assert measure(short_path, local_binding).json() == dict(usage=None, busy=False, can_compact=False,
                                                                         compaction=None)
                short_request = str(uuid4())
                rejected = client.post(short_path+'/compactions', json=dict(request_id=short_request, binding=local_binding))
                assert rejected.status_code == 409
                assert client.get(short_path+'/compactions/'+short_request).status_code == 404
                assert client.get(short_path).json()['compaction'] is None
                assert repo.read_context_compaction(**short_scope) is None
                assert short_transcript.read_bytes() == initial
                assert len(requests) == 4
    finally:
        allow_reply.set()
        provider.shutdown()
        provider.server_close()
        provider_thread.join(5)
