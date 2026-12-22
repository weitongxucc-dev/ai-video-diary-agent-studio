"""Installed SDK + shipped tools + real SQLite HTTP writes; synthetic model only.

Opaque fixture source bytes are never decoded, and no provider/media job is run.
"""
from script_seed_fixtures import script_seed_payload
import json
import pytest
import os
import subprocess
import shutil
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4
from types import SimpleNamespace
from dataclasses import asdict, replace
from app.creation.script_contracts import CreationTaskScript, CreationTaskScriptSection
from app.creation.contracts import NarrationSegment

import app.main as main
from app.assistant.result_projection import read_sdk_result
from app.assistant.runtime_checks import _pi_executable, runtime_node_path, sdk_module
from app.conversation_repository import ConversationRepository
from app.assistant_goal_continuation import GoalResultProjection, GoalCandidate
from test_typed_assistant_edits_api import metadata_http_state as metadata_http_state  # noqa: F401


@pytest.fixture(autouse=True)
def edit_result_native_guards(request, monkeypatch):
    # Apply to this slice's original metadata representatives before their
    # metadata_http_state dependency is resolved; SDK/media nodes are not run.
    selected = {'test_rejected_direct_request_replays_original_error_without_business_writes',
                'test_stale_canvas_save_records_definitive_refusal_for_original_request',
                'test_saved_subtitle_with_unproven_scope_retains_goal',
                'test_saved_track_only_subtitle_settles_without_a_background_turn',
                'test_http_exact_journal_source_is_readable_from_business_after_head_advances'}
    if request.node.originalname not in selected:
        return
    def forbidden(*args, **kwargs):
        pytest.fail('edit result metadata evidence forbids Popen/media/model/driver execution')
    monkeypatch.setattr(subprocess, 'Popen', forbidden)
    import _media_preview_test_fixtures as helpers
    import test_creation_execution as creation_helpers
    for owner in (helpers, creation_helpers):
        for name in ('write_synthetic_video', 'register_synthetic_video_asset',
                     'register_synthetic_profiles', 'synthetic_wav_bytes'):
            monkeypatch.setattr(owner, name, forbidden)
    monkeypatch.setattr(main, 'run_task_turn', forbidden)
    monkeypatch.setattr(main, 'start_assistant_continuation_driver', forbidden)
    monkeypatch.setattr(main.montage_renderer, 'render', forbidden)


SDK_RUNNER = r"""
import assert from 'node:assert/strict';
import {pathToFileURL} from 'node:url';
import {findPackageJSON} from 'node:module';
import {join,dirname} from 'node:path';
import {writeFile} from 'node:fs/promises';
let raw='';for await(const part of process.stdin)raw+=part;
const input=JSON.parse(raw);
const {openCreationSession}=await import(pathToFileURL(input.sessionModule));
const {createSessionResult}=await import(pathToFileURL(input.resultModule));
const {creationInputExtension}=await import(pathToFileURL(input.inputModule));
const {AssistantMessageEventStream}=await import(pathToFileURL(join(dirname(findPackageJSON('@earendil-works/pi-ai',pathToFileURL(input.modulePath))),
  'dist/utils/event-stream.js')));
await writeFile(join(input.cwd,'models.json'),JSON.stringify({providers:{'ai-video-diary':{
  baseUrl:'http://127.0.0.1:9',api:'openai-completions',apiKey:'unused',
  models:[{id:'synthetic-edit',contextWindow:32768,maxTokens:1024}],
}}}));
let current;
const inputExtension=creationInputExtension({getSession:()=>current.session,
  rebind:environment=>current.rebindTools({...process.env,...environment}),
  ask:async(phase,id,mode)=>{
    if(!input.inputBridge)return null;
    const response=await fetch(input.inputBridge,{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({phase,input_id:id,mode})});
    if(!response.ok)throw new Error(await response.text());
    return response.json();
  }});
if(input.subtitleOnly) {
  const {readCurrentTaskFacts}=await import(pathToFileURL(input.extensionPath));
  input.taskContext=await readCurrentTaskFacts();
}
current=await openCreationSession({...input,modelId:'synthetic-edit',systemPrompt:'按工具真实回执回答。',
  extensionFactories:input.inputBridge?[inputExtension]:[]});
const result=createSessionResult(input.sessionId);const events=[];
current.session.subscribe(event=>{result.observe(event);events.push(event);});
let index=0;
current.session.agent.streamFunction=(_model,context)=>{
  const stream=new AssistantMessageEventStream();const step=input.steps[index++];
  if(input.subtitleOnly) {
    const tools=context.messages[0].toolsAdded;
    const edit=tools.find(tool=>tool.name==='apply_typed_edit');
    assert.deepEqual(edit.parameters.properties.operation_type.enum,['UpdateSubtitleCue']);
    assert.ok(tools.some(tool=>tool.name==='codemode'));
    assert.ok(!tools.some(tool=>tool.name==='undo_last_edit'));
    assert.ok(current.session.getActiveToolNames().includes('undo_last_edit'));
    if(!step) {
      const view=JSON.parse(context.messages.at(-1).content[0].text);
      assert.equal(view.verified_subtitle.cues[0].text,input.steps.at(-1).args.text);
      assert.equal(view.verified_subtitle.timeline_version_id,view.result.operation.result_version_id);
      const currentFacts = JSON.parse(context.messages[1].content[0].text.split('\n').at(-1));
      assert.equal(currentFacts.current_timeline_version_id,view.result.operation.result_version_id);
      assert.deepEqual(currentFacts.subtitle_tracks,[view.verified_subtitle]);
      assert.ok(!view.result.montage);
      assert.ok(current.session.messages.at(-1).details.result.montage);
    }
  }
  queueMicrotask(()=>{
    const content=step?[{type:'toolCall',id:'actual-call-'+index,name:step.name,arguments:step.args}]
      :[{type:'text',text:'已取得本轮业务回执。'}];
    const message={role:'assistant',content,api:'openai-completions',provider:'ai-video-diary',model:'synthetic-edit',
      stopReason:step?'toolUse':'stop',timestamp:Date.now(),
      usage:{input:1,output:1,cacheRead:0,cacheWrite:0,totalTokens:2,cost:{input:0,output:0,cacheRead:0,cacheWrite:0,total:0}}};
    stream.push({type:'done',reason:message.stopReason,message});stream.end(message);
  });return stream;
};
try{await current.session.prompt(input.message,{source:'rpc'});
  if(inputExtension.getFailure())throw inputExtension.getFailure();
  process.stdout.write(JSON.stringify({...result.value(),input_id:inputExtension.getLastConsumedInputId() ?? process.env.AI_VIDEO_DIARY_AGENT_TURN_ID ?? null,
    history_count:current.session.messages.length})+'\n');
}finally{current.session.dispose();}
"""


def seed_direct_editor(state, tmp_path, monkeypatch, quoted):
    workspace_id = state.task.workspace_id
    assert workspace_id == "local"
    # Fixed confirmed editorial input, not evidence of script generation.
    script = CreationTaskScript("fixed-script", workspace_id, state.task.id, "fixture-run", "fixture-topic", "既有文案", "zh-CN",
        [CreationTaskScriptSection("section", "开头", "原字幕", "既有画面", ["fixture-evidence"])], selection_status="confirmed")
    task = replace(state.task, confirmed_script_id=script.id)
    plan = replace(state.repo.plan_records.get_creation_plan(workspace_id, task.plan_id), duration_target_seconds=15)
    with state.repo._connect() as conn:
        conn.execute("BEGIN")
        conn.execute("UPDATE creation_plans SET payload=? WHERE id=?", (json.dumps(asdict(plan),default=str),plan.id))
        conn.execute("INSERT INTO creation_task_scripts(id,workspace_id,task_id,run_id,payload,updated_at) VALUES(?,?,?,?,?,?)",
            (script.id,workspace_id,task.id,script.run_id,script_seed_payload(state.repo, conn, script),script.updated_at.isoformat()))
        conn.execute("UPDATE creation_tasks SET payload=? WHERE id=?",(json.dumps(asdict(task),default=str),task.id))
    audio_path=tmp_path / "outputs/artifacts/task/fixed-narration.wav"
    with wave.open(str(audio_path),"wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(b"\0\0" * 64000)
    # The declared preexisting narration still needs a real current member's
    # registered voice scope; no TTS or model is executed by this SDK edit test.
    from app.production import VersionedVoiceProfile
    from app.profiles.contracts import ProfileReference
    reference, _, _ = state.repo.import_voice_reference_wav(workspace_id, audio_path.read_bytes(),
        verified_owner_user_id=state.member.member_id)
    voice_asset = state.repo._asset_by_path(workspace_id, str(state.repo.resolve_workspace_media_reference(workspace_id, reference)))
    voice = state.repo.save_versioned_voice_profile(VersionedVoiceProfile(id='fixture-voice', workspace_id=workspace_id,
        version='1', language='zh', display_name='固定夹具声音', reference_audio_path=reference,
        reference_text='固定夹具参考文字', model_id='fixture-voice-model', reference=ProfileReference(asset_id=voice_asset.id)),
        verified_owner_user_id=state.member.member_id)
    plan = replace(plan, selected_voice=state.repo.creation_plan_voice_reference(workspace_id, voice.id, voice.version,
        viewer_user_id=state.member.member_id))
    with state.repo._connect() as conn:
        conn.execute('UPDATE creation_plans SET payload=? WHERE id=?', (json.dumps(asdict(plan), default=str), plan.id))
    state.repo.narration_artifacts.save_narration_artifact(replace(state.narration, audio_path=str(audio_path),
        voice_profile_id=voice.id, model_id=voice.model_id))
    segment=NarrationSegment("fixed-segment",workspace_id,task.id,script.id,"section","原字幕",state.narration.audio_path,4,16000,
        "fixture-input","fixture-voice","1","zh","fixture-rules","ready")
    state.repo.narration_records.save_narration_segments(workspace_id,task.id,script.id,[segment])
    state.base=replace(state.base,id="confirmed-input",parent_version_id=state.base.id,sequence=2,
        snapshot={**state.base.snapshot,"subtitle_track_ids":["confirmed-zh"],
                  "narration_segments":[json.loads(json.dumps(asdict(segment),default=str))]})
    if quoted:
        # Exercise a previous delivery without actually rendering or decoding it.
        from app.creation.contracts import CoverAsset
        montage = dict(state.base.snapshot['montage'], status='rendered',
            output_path='artifacts/task/old.mp4', subtitle_path='artifacts/task/old.srt')
        state.repo.montage_plan_adoption.save_creation_task_montage_plan(workspace_id, task.id, montage['id'], montage)
        cover = CoverAsset("before-cover", workspace_id, task.id, state.base.id, montage['output_path'], 0,
            "旧版封面", {}, {}, "video_frame", "test-engine", "artifacts/task/old.jpg", "fixture-transform", "valid")
        state.base = replace(state.base, snapshot={**state.base.snapshot, 'montage': montage, 'cover_asset_id': cover.id})
    state.repo.timeline_records.create_timeline_version(state.base)
    if quoted:
        state.repo.cover_records.create_cover_asset(cover)
    state.repo.subtitle_records.create_subtitle_track(replace(state.track,id="confirmed-zh",timeline_version_id=state.base.id))
    conversations = ConversationRepository(state.repo.database_path)
    monkeypatch.setattr(main, "conversation_repo", conversations)
    # The cached continuation service owns the repository from its first use.
    monkeypatch.setattr(main, "_goal_continuation_service", None)
    monkeypatch.setattr(main, "settings", replace(main.settings, database_path=state.repo.database_path))
    monkeypatch.setattr(main, "creation_execution", main._new_creation_execution(state.repo))
    monkeypatch.setattr(main, "_workspace_settings_for", lambda _: SimpleNamespace(
        effective_llm_provider="synthetic", effective_llm_model="synthetic-edit", effective_llm_api_key=None))
    monkeypatch.setattr(main, "_wake_assistant_continuations", lambda: None)
    return conversations


@pytest.mark.parametrize("metadata_http_state", ["local"], indirect=True)
@pytest.mark.parametrize("quoted", [False, True], ids=["legacy-home", "explicit-task"])
def test_real_sdk_subtitle_rounds_canvas_replay_restore_and_undo(metadata_http_state, tmp_path, monkeypatch, quoted):
    state = metadata_http_state
    workspace_id = state.task.workspace_id
    task = state.task
    conversations = seed_direct_editor(state, tmp_path, monkeypatch, quoted)
    # Exercise the installed SDK path independently of the deterministic router.
    monkeypatch.setattr("app.assistant.task_turn_use_case.resolve_local_edit", lambda *args, **kwargs: None)
    requests = []
    input_headers = []
    delivery = {}

    class Bridge(BaseHTTPRequestHandler):
        def exchange(self):
            length = int(self.headers.get("content-length", "0"))
            body = self.rfile.read(length) if length else None
            if self.path == "/fixture/input-checkpoint":
                value=json.loads(body)
                if value["phase"] == "next" and not delivery.get("input_id") and any(
                        item[1].endswith("/edits/exact") for item in requests[delivery["request_offset"]:]):
                    current=conversations.get(chat["id"],workspace_id,state.member.member_id)
                    message=delivery["message"]
                    saved=conversations.save_draft(chat["id"],workspace_id,state.member.member_id,message,current["draft_version"])
                    input_id=str(uuid4())
                    accepted=state.client.post(f"/api/assistant/conversations/{chat['id']}/inputs",json={
                        "target_turn_id":delivery["turn_id"],"client_request_id":input_id,"message":message,"mode":"steer",
                        "expected_draft_version":saved["draft_version"],"expected_reference_version":saved["reference_version"]})
                    assert accepted.status_code == 200,accepted.text
                    delivery["input_id"]=input_id
                result=delivery["handler"](value["phase"],value.get("input_id"),value.get("mode"))
                self.send_response(200)
                self.send_header("Content-Type","application/json")
                self.end_headers()
                self.wfile.write(json.dumps(result).encode())
                return
            response = state.client.request(self.command, self.path, content=body,
                headers={"Content-Type": "application/json", "X-Local-Member-Token": state.token,
                    **({"X-Assistant-Input-ID":self.headers["X-Assistant-Input-ID"]} if self.headers.get("X-Assistant-Input-ID") else {})})
            requests.append((self.command, self.path, json.loads(body) if body else None, response.status_code))
            input_headers.append(self.headers.get("X-Assistant-Input-ID"))
            self.send_response(response.status_code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(response.content)
        do_GET = exchange
        do_POST = exchange
        def log_message(self, *_args): pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Bridge)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    api_root = Path(__file__).parents[1]
    executable = _pi_executable()
    module = sdk_module(executable)
    node = shutil.which("node", path=runtime_node_path(executable, os.environ.get("PATH", "")))
    assert node and module, "Installed Node and Pi SDK required"
    runner = tmp_path / "sdk-direct-edit.mjs"
    runner.write_text(SDK_RUNNER)
    cwd = tmp_path / "session"
    cwd.mkdir()
    outputs = []
    controls = ["read_current_task", "read_task_edit_capabilities", "apply_typed_edit",
                "read_task_object", "read_typed_edit_request", "codemode",
                "read_edit_control_context", "undo_last_edit", "record_input_understanding"]

    def run_sdk(_settings, **kwargs):
        capabilities = state.client.get(state.url + "/assistant/edit-capabilities").json()
        assert "UpdateSubtitleCue" in [item["operation_type"] for item in capabilities["direct_apply"]["operations"]]
        version = kwargs["task_version"]
        env = {key: os.environ[key] for key in ("PATH", "TMPDIR") if key in os.environ}
        env.update(AI_VIDEO_DIARY_AGENT_API_BASE=f"http://127.0.0.1:{server.server_port}",
            AI_VIDEO_DIARY_AGENT_TASK_ID=state.task.id, AI_VIDEO_DIARY_AGENT_STAGE="montage",
            AI_VIDEO_DIARY_AGENT_TURN_ID=kwargs["turn_id"], AI_VIDEO_DIARY_AGENT_USER_INSTRUCTION=kwargs["message"],
            AI_VIDEO_DIARY_AGENT_LOCAL_MEMBER_TOKEN=state.token,
            AI_VIDEO_DIARY_AGENT_TASK_VERSION=json.dumps(version),
            AI_VIDEO_DIARY_AGENT_EDIT_CAPABILITIES=json.dumps(capabilities),
            AI_VIDEO_DIARY_AGENT_PI_MODULE=str(module), AI_VIDEO_DIARY_AGENT_BUSINESS_TOOLS=",".join(controls))
        steps = [{"name": "read_current_task", "args": {}}]
        bridge=None
        if kwargs["message"] in {"先改成旧输入文字，然后继续生成视频","先修改，追加输入只作澄清"}:
            clarification=kwargs["message"] == "先修改，追加输入只作澄清"
            delivery.clear()
            delivery.update(handler=kwargs["input_handler"],turn_id=kwargs["turn_id"],request_offset=len(requests),
                message="只澄清当前保存结果，不再修改或生成" if clarification else "把字幕改成追加输入文字，然后继续生成视频")
            bridge=f"http://127.0.0.1:{server.server_port}/fixture/input-checkpoint"
            steps += [{"name":"apply_typed_edit","args":{"operation_type":"UpdateSubtitleCue","cue_id":"cue","text":"澄清前的修改" if clarification else "旧输入文字"}}]
            steps += [{"name":"read_current_task","args":{}},
                {"name":"record_input_understanding","args":{"kind":"clarification" if clarification else "effective_modification",
                    "summary":"仅澄清已保存结果，停止后续动作" if clarification else "按追加要求修改当前字幕并继续制作",
                    "target_refs":["cue:cue"]}}]
            if not clarification:
                steps += [{"name":"read_task_edit_capabilities","args":{}},
                {"name":"apply_typed_edit","args":{"operation_type":"UpdateSubtitleCue","cue_id":"cue","text":"追加输入文字"}}]
        elif kwargs["message"] == "撤销上一步修改":
            steps += [{"name": "read_edit_control_context", "args": {}}, {"name": "undo_last_edit", "args": {}}]
        elif kwargs["message"] == "画布改成横屏16:9":
            steps += [{"name":"apply_typed_edit","args":{"operation_type":"ChangeCanvas","aspect_ratio":"16:9","fit_mode":"fit"}}]
        else:
            steps += [{"name": "apply_typed_edit", "args": {
                "operation_type": "UpdateSubtitleCue", "cue_id": "cue", "text": replacements[kwargs["message"]]}}]
        result = subprocess.run([node, str(runner)], env=env, cwd=cwd, text=True, capture_output=True,
            timeout=30, input=json.dumps({"modulePath": str(module), "cwd": str(cwd),
                "sessionModule": str(api_root / "agent_runtime/session.mjs"),
                "resultModule": str(api_root / "agent_runtime/result.mjs"),
                "inputModule": str(api_root / "agent_runtime/input-delivery.mjs"), "inputBridge":bridge,
                "extensionPath": str(api_root / "agent_tools/diary_tools.ts"),
                "sessionDir": str(cwd / "sessions"), "sessionId": session_id,
                "subtitleOnly": quoted and kwargs["message"] == next(iter(replacements)),
                "tools": controls, "message": kwargs["message"], "steps": steps}))
        assert result.returncode == 0, result.stderr
        output = json.loads(result.stdout)
        assert not any(item.get("isError") for item in output["tool_results"]), output["tool_results"]
        outputs.append(output)
        return read_sdk_result(result.stdout)

    monkeypatch.setattr(main, "run_task_turn", run_sdk)
    scope = {"scope_kind": "task", "scope_id": task.id} if quoted else {"scope_kind": "home", "scope_id": "home"}
    replacements = ({"把当前字幕改为：“第一轮文字”": "第一轮文字", "再把刚才那句改为：「第二轮文字，准备出片」": "第二轮文字，准备出片"}
        if quoted else {"把当前字幕改为：第一轮文字": "第一轮文字", "再把这句改为：第二轮文字": "第二轮文字"})
    chat = state.client.post("/api/assistant/conversations/current", json=scope).json()
    session_id = str(uuid4())
    replies = []
    try:
        for message in (*replacements, "撤销上一步修改", "画布改成横屏16:9", "撤销上一步修改"):
            current = state.repo.task_records.get_creation_task(workspace_id, state.task.id)
            version = state.repo.timeline_records.get_timeline_version(workspace_id, current.current_timeline_version_id)
            saved = conversations.get(chat["id"], workspace_id, state.member.member_id)
            draft = conversations.save_draft(chat["id"], workspace_id, state.member.member_id, message, saved["draft_version"])
            payload = {"conversation_id": chat["id"], "client_request_id": str(uuid4()),
                "message": message, "expected_draft_version": draft["draft_version"],
                "expected_reference_version": 0, "expected_timeline_version_id": version.id,
                "expected_timeline_sequence": version.sequence, "context_stage": "montage", "selected_object_refs": []}
            response = state.client.post(state.url + "/assistant/turn", json=payload)
            assert response.status_code == 200, response.text
            replies.append(response.json())
            replay = state.client.post(state.url + "/assistant/turn", json=payload)
            assert replay.status_code == 200 and replay.json()["turn_id"] == response.json()["turn_id"], replay.text
            if len(replies) < 3:
                assert response.json()["timeline_action"] == "apply"
                cue = state.repo.get_creation_task_montage_plan(workspace_id, state.task.id)["cues"][0]
                assert cue["text"] == replacements[message]
                if quoted:
                    restarted = ConversationRepository(conversations.database_path)
                    actual_turn = restarted.get_turn(response.json()['turn_id'])
                    completion = actual_turn['result']['completed_local_edit']
                    assert completion['scope'] == 'single_subtitle_text_edit' and completion['text_after'] == cue['text']
                    assert restarted.get_task_goal(actual_turn['id']) is None
                    assert not restarted.goal_event_candidates()
                locator=response.json()["edit_request"]
                saved_source=state.repo.execution_records.get_task_event(workspace_id,f"event_edit_locator_{response.json()['turn_id']}_{locator['request_id']}").payload["source"]
                assert saved_source["expected_timeline_version_id"] == version.id
                candidate={"workspace_id":workspace_id,"task_id":task.id,"event_id":f"recovered-{len(replies)}",
                    "request":{"locator":locator}}
                context=GoalCandidate(candidate,saved_source,{"status":"completed"},None,
                    state.repo.task_records.get_creation_task(workspace_id,task.id),False)
                owner=GoalResultProjection(state.repo,conversations)
                observed=owner.request_result(context,{"status_code":200,"response":locator["result"]},runtime_available=False)
                projection=owner.request_projection(context,observed,{"edit_request":locator})
                assert projection.event["status"] == "confirmed" and projection.event["phase"] == "apply"
                assert projection.response_patch["timeline_action"] == "apply"
                assert projection.event["result_version_id"] == context.task.current_timeline_version_id
                if quoted:
                    original_turns = len(restarted.list_turns(chat['id']))
                    monkeypatch.setattr(main, "LEGACY_WORKSPACE_ID", workspace_id)
                    main._reconcile_assistant_business_results()
                    assert main._goal_service().reconcile() == 0
                    assert len(restarted.list_turns(chat['id'])) == original_turns
                    assert restarted.get_turn(actual_turn['id'])['assistant_text'] == completion['summary']
                    if len(replies) == 2:
                        assert restarted.completed_local_edit(replies[0]['turn_id'], replies[0]['edit_request']) is None
                    assert restarted.completed_local_edit(actual_turn['id'], {**locator, 'status': 'unknown'}) is None
            if len(replies) == 4:
                assert response.json()["timeline_action"] == "apply"
                assert state.repo.get_creation_task_montage_plan(workspace_id,task.id)["aspect_ratio"] == "16:9"
            if response.json().get('timeline_action') == 'apply' or message == "撤销上一步修改":
                runs = state.repo.agent_run_records
                run = runs.find_agent_run_by_idempotency_key(f"assistant-turn:{response.json()['turn_id']}")
                assert [e.refs['timeline_version_id'] for e in runs.list_events(workspace_id, run.id)
                        if e.event_type == 'timeline.committed'] == [
                    state.repo.task_records.get_creation_task(workspace_id, task.id).current_timeline_version_id]
            if message == "撤销上一步修改":
                restored = response.json()['timeline_restore']
                assert restored['action'] == restored['receipt']['action'] == 'undo'
                assert restored['receipt']['status'] == 'applied'
                assert restored['receipt']['task_id'] == task.id
                assert restored['receipt']['request_id'] == restored['request_id']
                assert state.repo.task_records.get_creation_task(workspace_id, task.id).current_timeline_version_id == restored['receipt']['result_version_id']
        assert state.repo.get_creation_task_montage_plan(workspace_id, state.task.id)['aspect_ratio'] == '9:16'
        assert state.repo.get_creation_task_montage_plan(workspace_id, state.task.id)["cues"][0]["text"] == "第一轮文字"
        undo_writes = [item for item in requests if item[0] == 'POST' and item[1].endswith('/timeline/undo')]
        assert len(undo_writes) == len({item[2]['request_id'] for item in undo_writes}) == 2
        writes = [item for item in requests if item[0] == "POST" and item[1].endswith("/edits/exact")]
        assert len(writes) == 3
        assert all(item[3] == 200 for item in writes)
        assert len({item[2]["request_id"] for item in writes}) == 3
        for _, _, body, _ in writes:
            receipt = state.client.get(state.url + f"/assistant/edit-requests/{body['request_id']}?phase=apply")
            assert receipt.status_code == 200, receipt.text
            assert receipt.json()["status"] == "recorded"
            assert receipt.json()["submitted_input"]["assistant_turn_id"] == body["assistant_turn_id"]
            assert receipt.json()["result"]["operation"]["operation_type"] == body["operation_type"]
        assert [output["history_count"] for output in outputs] == sorted({output["history_count"] for output in outputs})
        reopened = ConversationRepository(conversations.database_path)
        assert [turn["status"] for turn in reopened.list_turns(chat["id"])] == ["completed"] * 5
        assert state.repo.timeline_records.get_timeline_version(workspace_id, state.base.id).snapshot == state.base.snapshot
        assert state.repo.task_records.get_creation_task(workspace_id, state.task.id).narration_cache_key == state.narration.cache_key
        current=state.repo.task_records.get_creation_task(workspace_id,state.task.id)
        version=state.repo.timeline_records.get_timeline_version(workspace_id,current.current_timeline_version_id)
        saved=conversations.get(chat["id"],workspace_id,state.member.member_id)
        message="先改成旧输入文字，然后继续生成视频"
        draft=conversations.save_draft(chat["id"],workspace_id,state.member.member_id,message,saved["draft_version"])
        response=state.client.post(state.url+"/assistant/turn",json={"conversation_id":chat["id"],
            "client_request_id":str(uuid4()),"message":message,"expected_draft_version":draft["draft_version"],
            "expected_reference_version":draft["reference_version"],"expected_timeline_version_id":version.id,
            "expected_timeline_sequence":version.sequence,"context_stage":"montage","selected_object_refs":[]})
        assert response.status_code == 200,response.text
        root_id=response.json()["turn_id"]
        receipt=conversations.list_inputs(chat["id"],workspace_id,state.member.member_id)[0]
        assert receipt["input_id"] == delivery["input_id"] and receipt["status"] == "completed"
        goal=conversations.get_task_goal(root_id)
        assert goal["source_input_id"] == receipt["input_id"]
        edits=[item["result"]["details"] for item in outputs[-1]["tool_results"] if item["toolName"] == "apply_typed_edit"]
        assert [item["input_id"] for item in edits] == [None,receipt["input_id"]]
        assert edits[-1]["input_turn_id"] == root_id
        assert input_headers[-1] == receipt["input_id"]
        assert state.repo.get_creation_task_montage_plan(workspace_id,state.task.id)["cues"][0]["text"] == "追加输入文字"
        locator=response.json()["edit_request"]
        source=state.repo.execution_records.get_task_event(workspace_id,f"event_edit_locator_{root_id}_{locator['request_id']}").payload["source"]
        assert source["input_id"] == receipt["input_id"] and source["expected_timeline_version_id"] == receipt["request_context"]["target_snapshot"]["timeline_version_id"]
        monkeypatch.setattr(main,"LEGACY_WORKSPACE_ID",workspace_id)
        assert main._reconcile_assistant_business_results() > 0
        continuations=[]
        def read_after_apply(_settings,**kwargs):
            continuations.append(kwargs)
            assert kwargs["continuation_context"]["source_input_id"] == receipt["input_id"]
            assert kwargs["continuation_context"]["business_event"]["phase"] == "apply"
            assert kwargs["task_version"]["timeline_version_id"] == locator["result"]["operation"]["result_version_id"]
            assert "然后继续生成视频" in kwargs["message"]
            assert kwargs["caller_user_id"] == state.member.member_id
            return "已读取真实保存结果，本测试不启动媒体。",None
        monkeypatch.setattr(main,"run_task_turn",read_after_apply)
        assert main._goal_service().reconcile() == 1 and len(continuations) == 1
        assert main._goal_service().reconcile() == 0
        assert conversations.list_turns(chat["id"])[-1]["user_message"] == ""
        assert len([item for item in requests if item[0] == "POST" and item[1].endswith("/edits/exact")]) == 5
        monkeypatch.setattr(main,"run_task_turn",run_sdk)
        version=state.repo.timeline_records.get_timeline_version(workspace_id,state.repo.task_records.get_creation_task(workspace_id,state.task.id).current_timeline_version_id)
        saved=conversations.get(chat["id"],workspace_id,state.member.member_id)
        message="先修改，追加输入只作澄清"
        draft=conversations.save_draft(chat["id"],workspace_id,state.member.member_id,message,saved["draft_version"])
        clarified=state.client.post(state.url+"/assistant/turn",json={"conversation_id":chat["id"],"client_request_id":str(uuid4()),
            "message":message,"expected_draft_version":draft["draft_version"],"expected_reference_version":draft["reference_version"],
            "context_stage":"montage","selected_object_refs":[],"expected_timeline_version_id":version.id,"expected_timeline_sequence":version.sequence})
        assert clarified.status_code == 200,clarified.text
        assert clarified.json()["timeline_action"] is None and clarified.json()["edit_request"] is None
        assert outputs[-1]["input_id"] == delivery["input_id"]
        old_receipts=[item["result"]["details"] for item in outputs[-1]["tool_results"] if item["toolName"] == "apply_typed_edit"]
        assert len(old_receipts) == 1 and old_receipts[0]["input_id"] is None
        assert conversations.get_task_goal(clarified.json()["turn_id"]) is None
        assert conversations.list_inputs(chat["id"],workspace_id,state.member.member_id)[-1]["status"] == "completed"
        original_receipt=state.client.get(old_receipts[0]["query_url"])
        assert original_receipt.status_code == 200 and original_receipt.json()["result_status_code"] == 200
        assert len([item for item in requests if item[0] == "POST" and item[1].endswith("/edits/exact")]) == 6
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)



@pytest.mark.parametrize("metadata_http_state", ["local"], indirect=True)
@pytest.mark.parametrize("ambiguous", [False, True], ids=["one-pending", "two-pending"])
def test_real_sdk_rejects_pending_subtitle_and_cold_read_cannot_adopt(metadata_http_state, tmp_path, monkeypatch, ambiguous):
    from fastapi.testclient import TestClient
    from app.audio_timeline import AudioTimeline
    from app.montage import creation_task_montage_plan_to_payload

    state = metadata_http_state
    workspace = state.task.workspace_id
    # Existing confirmed input for a metadata-only editing task.
    script = CreationTaskScript("fixed-script", workspace, state.task.id, "fixture-run", "fixture-topic",
        "既有文案", "zh-CN", [CreationTaskScriptSection("section", "开头", "原字幕", "既有画面", [])],
        selection_status="confirmed")
    task = replace(state.task, confirmed_script_id=script.id, narration_cache_key=None)
    with state.repo._connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("INSERT INTO creation_task_scripts(id,workspace_id,task_id,run_id,payload,updated_at) VALUES(?,?,?,?,?,?)",
            (script.id, workspace, task.id, script.run_id, script_seed_payload(state.repo, conn, script), script.updated_at.isoformat()))
        conn.execute("UPDATE creation_tasks SET payload=? WHERE id=?", (json.dumps(asdict(task), default=str), task.id))
    montage = creation_task_montage_plan_to_payload(replace(state.plan, narration_audio_path=None, audio_timeline=AudioTimeline()))
    state.repo.montage_plan_adoption.save_creation_task_montage_plan(workspace, task.id, state.plan.id, montage)
    state.base = replace(state.base, id="silent-subtitle-base", parent_version_id=state.base.id, sequence=2,
        snapshot={"montage": montage, "subtitle_track_ids": ["silent-zh"]})
    state.repo.timeline_records.create_timeline_version(state.base)
    state.track = replace(state.track, id="silent-zh", timeline_version_id=state.base.id)
    state.repo.subtitle_records.create_subtitle_track(state.track)
    conversations = ConversationRepository(state.repo.database_path)
    monkeypatch.setattr(main, "conversation_repo", conversations)
    monkeypatch.setattr(main, "_goal_continuation_service", None)
    monkeypatch.setattr(main, "settings", replace(main.settings, database_path=state.repo.database_path))
    monkeypatch.setattr(main, "creation_execution", main._new_creation_execution(state.repo))
    monkeypatch.setattr(main, "_workspace_settings_for", lambda _: SimpleNamespace(
        effective_llm_provider="synthetic", effective_llm_model="synthetic-edit", effective_llm_api_key=None))

    def no_media(*_args, **_kwargs):
        pytest.fail("subtitle preview and refusal must not request a media runtime")
    monkeypatch.setattr(main, "_creation_runtime", no_media)
    monkeypatch.setattr(main.montage_renderer, "render", no_media)

    calls = []
    discard_refusals = []

    class Bridge(BaseHTTPRequestHandler):
        def exchange(self):
            response = state.client.request(self.command, self.path,
                content=self.rfile.read(int(self.headers.get("content-length", "0"))),
                headers={"Content-Type": "application/json"})
            calls.append((self.command, self.path, response.status_code))
            if self.command == "POST" and self.path.endswith("/reject") and response.status_code == 409:
                discard_refusals.append(response.json()["detail"])
            self.send_response(response.status_code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(response.content)

        do_GET = exchange
        do_POST = exchange

        def log_message(self, *_args):
            pass

    executable = _pi_executable()
    module = sdk_module(executable)
    node = shutil.which("node", path=runtime_node_path(executable, os.environ.get("PATH", "")))
    assert node and module, "Installed Node and Pi SDK required"
    api = Path(__file__).parents[1]
    runner = tmp_path / "refusal-sdk.mjs"
    runner.write_text(SDK_RUNNER)
    session_id = str(uuid4())
    preview_message = "先看看把第一条字幕改成新字幕的方案，等我确认。"
    alternate_message = "再看看把第一条字幕改成另一条字幕的方案，等我确认。"
    refusal_message = "不要采用刚才的字幕修改方案，请取消这份待确认的修改，保留当前作品。"
    tools = ["read_current_task", "read_task_edit_capabilities", "preview_typed_edit",
             "read_edit_control_context", "discard_edit_proposal"]

    def run_sdk(_settings, **kwargs):
        message = kwargs["message"]
        steps = [{"name": "read_current_task", "args": {}}]
        if message in {preview_message, alternate_message}:
            steps += [{"name": "read_task_edit_capabilities", "args": {}},
                {"name": "preview_typed_edit", "args": {"operation_type": "UpdateSubtitleCue",
                    "track_id": state.track.id, "cue_id": "cue",
                    "text": "新字幕" if message == preview_message else "另一条字幕"}}]
        else:
            assert message == refusal_message
            steps += [{"name": "read_edit_control_context", "args": {}},
                      {"name": "discard_edit_proposal", "args": {"proposal_index": 2 if ambiguous else 1}}]
        env = {key: os.environ[key] for key in ("PATH", "TMPDIR") if key in os.environ}
        env.update(AI_VIDEO_DIARY_AGENT_API_BASE=f"http://127.0.0.1:{server.server_port}",
            AI_VIDEO_DIARY_AGENT_TASK_ID=state.task.id, AI_VIDEO_DIARY_AGENT_STAGE="montage",
            AI_VIDEO_DIARY_AGENT_TURN_ID=kwargs["turn_id"], AI_VIDEO_DIARY_AGENT_USER_INSTRUCTION=message,
            AI_VIDEO_DIARY_AGENT_LOCAL_MEMBER_TOKEN=state.token,
            AI_VIDEO_DIARY_AGENT_TASK_VERSION=json.dumps(kwargs["task_version"]),
            AI_VIDEO_DIARY_AGENT_EDIT_CAPABILITIES=json.dumps(state.client.get(
                state.url + "/assistant/edit-capabilities").json()),
            AI_VIDEO_DIARY_AGENT_PI_MODULE=str(module), AI_VIDEO_DIARY_AGENT_BUSINESS_TOOLS=",".join(tools))
        result = subprocess.run([node, str(runner)], env=env, cwd=tmp_path, capture_output=True, text=True,
            timeout=30, input=json.dumps({"modulePath": str(module), "cwd": str(tmp_path),
                "sessionModule": str(api / "agent_runtime/session.mjs"), "resultModule": str(api / "agent_runtime/result.mjs"),
                "inputModule": str(api / "agent_runtime/input-delivery.mjs"),
                "extensionPath": str(api / "agent_tools/diary_tools.ts"), "sessionDir": str(tmp_path / "sessions"),
                "sessionId": session_id, "tools": tools, "message": message, "steps": steps}))
        assert result.returncode == 0, result.stderr
        errors = [item["toolName"] for item in json.loads(result.stdout)["tool_results"] if item.get("isError")]
        assert not set(errors) - ({"discard_edit_proposal"} if ambiguous else set()), result.stdout
        return read_sdk_result(result.stdout)

    def send(message, *, expected_status=200):
        saved = state.client.get(chat_path)
        assert saved.status_code == 200, saved.text
        draft = state.client.patch(chat_path, json={"draft_text": message,
            "expected_draft_version": saved.json()["draft_version"]})
        assert draft.status_code == 200, draft.text
        request_id = str(uuid4())
        response = state.client.post(state.url + "/assistant/turn", json={"conversation_id": chat_id,
            "client_request_id": request_id, "message": message, "expected_draft_version": draft.json()["draft_version"],
            "expected_reference_version": draft.json()["reference_version"], "expected_timeline_version_id": state.base.id,
            "expected_timeline_sequence": state.base.sequence, "context_stage": "montage", "selected_object_refs": []})
        assert response.status_code == expected_status, response.text
        if expected_status == 200:
            return response.json(), request_id
        receipt = state.client.get(chat_path + f"/requests/{request_id}")
        assert receipt.status_code == 200, receipt.text
        return receipt.json(), request_id

    chat_response = state.client.post("/api/assistant/conversations/current", json={"scope_kind": "task", "scope_id": state.task.id})
    assert chat_response.status_code == 200, chat_response.text
    chat_id = chat_response.json()["id"]
    chat_path = f"/api/assistant/conversations/{chat_id}"
    plan = state.repo.get_creation_task_montage_plan(workspace, state.task.id)
    jobs = state.repo.job_records.list_job_runs(workspace, state.task.id)
    versions = state.repo.timeline_records.list_timeline_versions(workspace, state.task.id)
    monkeypatch.setattr(main, "run_task_turn", run_sdk)
    with ThreadingHTTPServer(("127.0.0.1", 0), Bridge) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            preview, _ = send(preview_message)
            proposal = preview["edit_preview"]["proposal"]
            path = state.url + f"/edits/{proposal['id']}"
            assert proposal["status"] == "proposed"
            goal = conversations.get_task_goal(preview["turn_id"])
            assert goal["status"] == "waiting_adoption"
            assert state.client.get(path).status_code == 200
            if ambiguous:
                other_preview, _ = send(alternate_message)
                other = other_preview["edit_preview"]["proposal"]
                pending = state.client.get(state.url + "/edit-controls").json()["proposals"]
                assert [item["id"] for item in pending] == [other["id"], proposal["id"]]
            refusal, request_id = send(refusal_message, expected_status=503 if ambiguous else 200)
            assert [call for call in calls if call[0] == "POST" and call[1].endswith("/reject")] == [
                ("POST", path + "/reject", 409 if ambiguous else 200)]
            if ambiguous:
                assert len(discard_refusals) == 1 and "请明确选择哪一份" in discard_refusals[0]
        finally:
            server.shutdown()
            worker.join(timeout=5)

    # Fresh owners on the same SQLite project the saved refusal to conversation history.
    cold_repo = type(state.repo)(state.repo.database_path, state.repo.video_library_path)
    monkeypatch.setattr(main, "production_repo", cold_repo)
    monkeypatch.setattr(main, "creation_execution", main._new_creation_execution(cold_repo))
    monkeypatch.setattr(main, "conversation_repo", ConversationRepository(cold_repo.database_path))
    monkeypatch.setattr(main, "_goal_continuation_service", None)
    cold = TestClient(main.app, headers={"X-Local-Member-Token": state.token})
    main._reconcile_assistant_business_results()
    receipt = cold.get(chat_path + f"/requests/{request_id}")
    assert receipt.status_code == 200, receipt.text
    assert receipt.json()["turn_id"] == refusal["turn_id"]
    history = cold.get(chat_path)
    assert history.status_code == 200, history.text
    if ambiguous:
        assert [turn["id"] for turn in history.json()["turns"]] == [preview["turn_id"], other_preview["turn_id"], refusal["turn_id"]]
        assert {item["id"] for item in cold.get(state.url + "/edit-controls").json()["proposals"]} == {proposal["id"], other["id"]}
        assert cold_repo.timeline_records.list_timeline_versions(workspace, state.task.id) == versions
        assert cold_repo.get_creation_task_montage_plan(workspace, state.task.id) == plan
        assert cold_repo.job_records.list_job_runs(workspace, state.task.id) == jobs
        return
    first, decision = history.json()["turns"]
    assert (first["id"], decision["id"]) == (preview["turn_id"], refusal["turn_id"])
    result = first["result"]["continuation"]
    assert (result["status"], result["actionable"], result["proposal_id"], result["base_version_id"]) == (
        "rejected", False, proposal["id"], state.base.id)
    assert first["result"]["goal_continuation"]["status"] != "waiting_adoption"
    assert cold_repo.edit_records.get_edit_proposal(workspace, proposal["id"]).status == "rejected"
    assert not cold.get(state.url + "/edit-controls").json()["proposals"]
    assert cold.get(path).status_code == 409
    assert cold.post(path + "/confirm").status_code == 409
    assert cold_repo.task_records.get_creation_task(workspace, state.task.id).current_timeline_version_id == state.base.id
    assert cold_repo.timeline_records.list_timeline_versions(workspace, state.task.id) == versions
    assert cold_repo.get_creation_task_montage_plan(workspace, state.task.id) == plan
    assert cold_repo.job_records.list_job_runs(workspace, state.task.id) == jobs


@pytest.mark.parametrize('message,text,multi_cue', [
    ('把底部字幕改为「新字幕」并保存。保留 0 至 3 秒时段。', '新字幕', False),
    ('把字幕改为「新字幕」并保存。保留 2 个镜头。', '新字幕', False),
    ('把顶部中文字幕改为「新字幕」并保存。', '新字幕', False),
    ('把字幕改为「新字幕」并保存。不制作，继续调整音乐。', '新字幕', False),
    ('把当前字幕改为：“新字幕”，然后导出成片。', '新字幕', False),
    ('把当前字幕改为：“新字幕”然后回放“原片”', '新字幕”然后回放“原片', False),
    ('把当前字幕改为：新字幕给我生成成片', '新字幕给我生成成片', False),
    ('把当前字幕改为：新字幕', '新字幕', False),
    ('把当前字幕改为：“新字幕”，然后回放。', '新字幕', False),
    ('把当前字幕改为：新字幕然后出片', '新字幕然后出片', False),
    ('再把刚才那句改为：“新字幕”', '新字幕', False),
    ('把当前字幕改为：“另一条字幕”', '新字幕', False),
    ('把当前字幕改为：“新字幕”', '新字幕', True),
])
def test_saved_subtitle_with_unproven_scope_retains_goal(metadata_http_state, monkeypatch, message, text, multi_cue):
    state = metadata_http_state
    if multi_cue:
        cue = state.track.cues[0]
        state.base = state.repo.timeline_records.create_timeline_version(replace(state.base, id='two-cues', sequence=2,
            parent_version_id=state.base.id, snapshot={**state.base.snapshot, 'subtitle_track_ids': ['two-cues-track']}))
        state.repo.subtitle_records.create_subtitle_track(replace(state.track, id='two-cues-track',
            timeline_version_id=state.base.id, cues=[replace(cue, end_seconds=2),
                replace(cue, id='second-cue', start_seconds=2, text='第二条旧字幕')]))
    conversations, turn, receipt = save_one_subtitle(state, monkeypatch, message, text)
    assert conversations.completed_local_edit(turn['id'], receipt) is None
    conversations.finish_turn(turn['id'], 'completed', '字幕已保存', result={
        'response': {'edit_request': receipt}, 'goal_business_actions': [{'kind': 'edit_request', 'id': receipt['request_id']}]})
    assert conversations.register_task_goal(turn['id'])['status'] == 'waiting_result'


def save_one_subtitle(state, monkeypatch, message, text):
    from app.creation_execution import CreationExecutionActor
    workspace, task_id, member_id = state.task.workspace_id, state.task.id, state.member.member_id
    conversations = ConversationRepository(state.repo.database_path)
    monkeypatch.setattr(main, 'conversation_repo', conversations)
    chat = conversations.create(workspace, member_id, 'task', task_id)
    conversations.save_draft(chat['id'], workspace, member_id, message, 0)
    version = {'timeline_version_id': state.base.id, 'timeline_sequence': state.base.sequence}
    turn, _ = conversations.create_turn_idempotent(chat['id'], workspace, member_id, message, str(uuid4()), 1,
        {'kind': 'task', 'task_id': task_id, 'target_snapshot': version})
    origin = {**conversations.task_turn_source(turn['id'], workspace, member_id, task_id), 'assistant_turn_id': turn['id']}
    task = state.repo.task_records.get_creation_task(workspace, task_id)
    request_id = str(uuid4())
    payload = {'request_id': request_id, 'operation_type': 'UpdateSubtitleCue', 'cue_id': 'cue', 'text': text,
        'expected_timeline_version_id': state.base.id, 'expected_timeline_sequence': state.base.sequence}
    actor = CreationExecutionActor(workspace, member_id)
    main._task_business().execute('apply_task_edit', {'payload': payload}, actor, task, {}, origin, {}, lambda conn: None)
    receipt = main._exact_preview_use_case().read_request_receipt(task, member_id, request_id, 'apply')
    assert receipt['status'] == 'recorded' and receipt['result']['operation']['status'] == 'applied'
    return conversations, turn, receipt


def test_saved_track_only_subtitle_settles_without_a_background_turn(metadata_http_state, monkeypatch):
    from app.audio_timeline import AudioTimeline
    from app.montage import creation_task_montage_plan_to_payload

    state = metadata_http_state
    montage = creation_task_montage_plan_to_payload(replace(
        state.plan, script_id=None, cues=[], narration_audio_path=None, audio_timeline=AudioTimeline()))
    state.repo.montage_plan_adoption.save_creation_task_montage_plan(
        state.task.workspace_id, state.task.id, montage['id'], montage)
    state.base = state.repo.timeline_records.create_timeline_version(replace(state.base, id='track-only', sequence=2,
        parent_version_id=state.base.id, snapshot={'montage': montage, 'subtitle_track_ids': ['current-track']}))
    state.repo.subtitle_records.create_subtitle_track(replace(state.track, id='current-track',
        timeline_version_id=state.base.id, style={**state.track.style, 'position': 'top'}))
    message = '把当前作品顶部那条新增中文字幕的文字改回「新的开头。」并直接保存。只改这条字幕的文字，保留顶部位置、0 至 4 秒时段、1 个镜头。不制作、不预览、不发布。'
    conversations, turn, receipt = save_one_subtitle(state, monkeypatch, message, '新的开头。')
    completion = conversations.completed_local_edit(turn['id'], receipt)
    assert completion and completion['result_version_id'] == receipt['result']['operation']['result_version_id']
    conversations.finish_turn(turn['id'], 'completed', '字幕已保存', result={
        'completed_local_edit': completion, 'response': {'edit_request': receipt},
        'goal_business_actions': [{'kind': 'edit_request', 'id': receipt['request_id']}]})
    assert conversations.register_task_goal(turn['id']) is None


def test_rejected_direct_request_replays_original_error_without_business_writes(metadata_http_state):
    state=metadata_http_state
    no_request=state.client.post(state.url+"/edits/exact",json={"operation_type":"UpdateSubtitleCue","cue_id":"cue","text":"不应写入",
        "assistant_turn_id":str(uuid4()),"expected_timeline_version_id":state.base.id,"expected_timeline_sequence":state.base.sequence})
    assert no_request.status_code == 422,no_request.text
    for changes,expected in (({"cue_id":"missing"},404),({"expected_timeline_version_id":"stale"},409)):
        payload={"operation_type":"UpdateSubtitleCue","cue_id":"cue","text":"未被采用的文字",
            "request_id":str(uuid4()),"expected_timeline_version_id":state.base.id,
            "expected_timeline_sequence":state.base.sequence,**changes}
        first=state.client.post(state.url+"/edits/exact",json=payload)
        assert first.status_code == expected, first.text
        replay=state.client.post(state.url+"/edits/exact",json=payload)
        assert replay.status_code == expected and replay.json()["detail"] == first.json()["detail"], replay.text
        receipt=state.client.get(state.url+f"/assistant/edit-requests/{payload['request_id']}?phase=apply")
        assert receipt.status_code == 200, receipt.text
        assert receipt.json()["result_status_code"] == expected
        assert receipt.json()["submitted_input"]["cue_id"] == payload["cue_id"]
    assert state.repo.task_records.get_creation_task("ws",state.task.id).current_timeline_version_id == state.base.id
    assert state.repo.edit_records.list_edit_operations("ws",state.task.id) == []


@pytest.mark.parametrize('timing', ['before_entry', 'before_commit'])
def test_stale_canvas_save_records_definitive_refusal_for_original_request(metadata_http_state, monkeypatch, timing):
    from app.creation_execution import CreationExecutionActor
    from app.schemas import CreationTaskExactEditRequest

    state = metadata_http_state
    base = {
        'expected_timeline_version_id': state.base.id,
        'expected_timeline_sequence': state.base.sequence,
    }
    competitor = CreationTaskExactEditRequest(
        **base, request_id=uuid4(), operation_type='ChangeCrop',
        clip_id='clip', fit_mode='fit', crop_x=.3, crop_y=.7,
    )
    winner_versions = []

    def save_competing_edit():
        actor = CreationExecutionActor('ws', state.member.member_id)
        result = main._exact_preview_use_case().apply(state.task, actor, competitor, identity=state.identity)
        assert result.status_code == 200, result.value
        winner_versions.append(result.value['operation']['result_version_id'])

    if timing == 'before_entry':
        save_competing_edit()
    else:
        confirm = state.repo.edit_adoption.confirm

        def confirm_after_competing_edit(*args, **kwargs):
            if kwargs['operation'].operation_type == 'ChangeCanvas':
                # The old request already has a prepared change. Let a separate write
                # commit before the canvas transaction takes its SQLite write lock.
                assert kwargs['operation'].base_version_id == state.base.id
                assert kwargs['connection'] is None
                assert not winner_versions
                save_competing_edit()
            return confirm(*args, **kwargs)

        monkeypatch.setattr(state.repo.edit_adoption, 'confirm', confirm_after_competing_edit)

    draft = {**base, 'request_id': str(uuid4()), 'operation_type': 'ChangeCanvas', 'aspect_ratio': '1:1'}
    rejected = state.client.post(state.url + '/edits/exact', json=draft)
    assert rejected.status_code == 409, rejected.text
    detail = rejected.json()['detail']
    assert isinstance(detail, dict), detail
    assert detail['error'] == 'canvas_version_changed'
    assert detail['submission_effect'] == 'not_submitted'

    original = state.client.get(state.url + f"/assistant/edit-requests/{draft['request_id']}?phase=apply")
    assert original.status_code == 200, original.text
    receipt = original.json()
    assert (receipt['status'], receipt['result_status_code']) == ('recorded', 409)
    assert receipt['request_id'] == draft['request_id']
    assert receipt['submitted_input'] == draft
    assert receipt['result'] == {'detail': detail}
    assert len(winner_versions) == 1 and winner_versions[0] != state.base.id
    assert state.repo.task_records.get_creation_task('ws', state.task.id).current_timeline_version_id == winner_versions[0]
    assert len(state.repo.timeline_records.list_timeline_versions('ws', state.task.id)) == 2
    assert len(state.repo.edit_records.list_edit_operations('ws', state.task.id)) == 1


def test_common_business_exact_apply_preview_and_linked_subtitle(metadata_http_state,monkeypatch):
    from app.creation_execution import CreationExecutionActor
    s=metadata_http_state
    actor=CreationExecutionActor('ws',s.member.member_id)
    conversations=ConversationRepository(s.repo.database_path)
    monkeypatch.setattr(main,'conversation_repo',conversations)
    chat=conversations.create('ws',s.member.member_id,'task',s.task.id)
    conversations.save_draft(chat['id'],'ws',s.member.member_id,'调整现有作品',0)
    turn,_=conversations.create_turn_idempotent(chat['id'],'ws',s.member.member_id,'调整现有作品',str(uuid4()),1,{'kind':'task','task_id':s.task.id})
    origin={**conversations.task_turn_source(turn['id'],'ws',s.member.member_id,s.task.id),'assistant_turn_id':turn['id']}
    business=main._task_business()
    def invoke(operation,action):
        task=s.repo.task_records.get_creation_task('ws',s.task.id)
        version=s.repo.timeline_records.get_timeline_version('ws',task.current_timeline_version_id)
        payload={**action,'request_id':str(uuid4()),'expected_timeline_version_id':version.id,
                 'expected_timeline_sequence':version.sequence}
        return business.execute(operation,{'payload':payload,'draft_only':True},actor,task,{},origin,{},lambda conn:None)
    preview=invoke('preview_task_edit',{'operation_type':'ChangeCanvas','aspect_ratio':'1:1'})
    assert preview['proposal']['operation']['operation_type']=='ChangeCanvas'
    assert s.repo.task_records.get_creation_task('ws',s.task.id).current_timeline_version_id==s.base.id
    canvas=invoke('apply_task_edit',{'operation_type':'ChangeCanvas','aspect_ratio':'1:1'})
    assert canvas['montage']['aspect_ratio']=='1:1'
    linked=invoke('apply_task_edit',{'operation_type':'DuplicateClip','clip_id':'clip'})
    assert len(linked['montage']['clips'])==2
    task=s.repo.task_records.get_creation_task('ws',s.task.id)
    track=s.repo.subtitle_records.list_subtitle_tracks('ws',task.id,timeline_version_id=task.current_timeline_version_id)[0]
    result=invoke('apply_task_edit',{'operation_type':'ReplaceSubtitleText','track_id':track.id,
        'find_text':track.cues[0].text,'replacement_text':'共同入口字幕'})
    current=s.repo.subtitle_records.list_subtitle_tracks('ws',task.id,timeline_version_id=result['operation']['result_version_id'])
    assert current[0].cues[0].text=='共同入口字幕'


@pytest.mark.parametrize('operation',['ChangeCanvas','ChangeCrop'])
def test_common_exact_rechecks_guard_in_real_commit(metadata_http_state,monkeypatch,operation):
    from datetime import datetime,timezone
    from app.creation.editing.metadata_use_case import EditPreviewRejected
    from app.creation.task_authorization import TaskAuthorizationUseCase
    from app.creation_execution import CreationExecutionActor
    from app.schemas import CreationTaskExactEditRequest
    s=metadata_http_state
    actor=CreationExecutionActor('ws',s.member.member_id)
    authority=TaskAuthorizationUseCase(s.repo,lambda identity:'ready')
    authority.ensure(s.task,actor,interactive=True)
    def guard(conn):
        assert conn.in_transaction
        if authority.status('ws',s.task.id,operation='task_goal',connection=conn,check_scope=False)!='valid':
            raise PermissionError('原任务授权已撤销')
    case=main._exact_preview_use_case(write_guard=guard)
    name='persist_subtitle_edit' if operation=='ChangeCanvas' else 'persist_montage_edit'
    persist=getattr(case.metadata,name)
    def revoke_before_commit(**values):
        current=s.repo.task_authorization_records.get_task_authorization('ws',s.task.id)
        s.repo.task_authorization_records.save_task_authorization(replace(current,revision=current.revision+1,revoked_at=datetime.now(timezone.utc)),
            expected_revision=current.revision)
        return persist(**values)
    monkeypatch.setattr(case.metadata,name,revoke_before_commit)
    action=({'aspect_ratio':'1:1'} if operation=='ChangeCanvas' else
        {'clip_id':'clip','fit_mode':'fit','crop_x':0.3,'crop_y':0.7})
    payload=CreationTaskExactEditRequest(operation_type=operation,**action,request_id=uuid4(),
        expected_timeline_version_id=s.base.id,expected_timeline_sequence=s.base.sequence)
    with pytest.raises(EditPreviewRejected) as error:
        case.apply(s.task,actor,payload,identity=s.identity)
    assert error.value.status_code==403
    assert s.repo.task_records.get_creation_task('ws',s.task.id).current_timeline_version_id==s.base.id
    assert s.repo.edit_records.list_edit_operations('ws',s.task.id)==[]


def test_business_original_read_survives_head_but_rejects_foreign_input_and_revocation(metadata_http_state,monkeypatch):
    from threading import Event
    from datetime import datetime,timezone
    from app.creation_execution import CreationExecutionActor
    from app.creation.task_authorization import TaskAuthorizationUseCase
    s=metadata_http_state
    conversations=ConversationRepository(s.repo.database_path)
    monkeypatch.setattr(main,'conversation_repo',conversations)
    chat=conversations.create('ws',s.member.member_id,'task',s.task.id)
    conversations.save_draft(chat['id'],'ws',s.member.member_id,'修改这个作品',0)
    turn,_=conversations.create_turn_idempotent(chat['id'],'ws',s.member.member_id,'修改这个作品',str(uuid4()),1,
        {'kind':'task','task_id':s.task.id})
    goal={'original_turn_id':turn['id'],'current_turn_id':turn['id'],'original_instruction':'修改这个作品',
        'workspace_id':'ws','member_id':s.member.member_id,'task_id':s.task.id,'conversation_id':chat['id'],
        'revision':0,'status':'running'}
    with conversations._connect() as conn:
        conversations._write_goal(conn,{'id':turn['id']},goal)
    actor=CreationExecutionActor('ws',s.member.member_id)
    authority=TaskAuthorizationUseCase(s.repo,lambda identity:'ready')
    granted=authority.ensure(s.task,actor,interactive=True)
    required=authority._requirements('ws',s.task.id)[1]
    s.repo.task_authorization_records.save_task_authorization(replace(granted,revision=granted.revision+1,
        resource_scope={**granted.resource_scope,'references':required['references']}),expected_revision=granted.revision)
    authority.bind_business_context(s.task,actor,goal,memory={})
    business=main._task_business()
    business.authorizations=authority
    binding={'workspace_id':'ws','task_id':s.task.id,'member_id':s.member.member_id,'conversation_id':chat['id'],
        'turn_id':turn['id'],'input_id':None,'goal_revision':0,
        'task_version':{'timeline_version_id':s.base.id,'timeline_sequence':s.base.sequence}}
    def call(operation,arguments):
        from app.assistant.task_business_adapter import TaskBusinessAdapter
        return TaskBusinessAdapter(business)(operation,arguments,call_id='fixture',tool_call_id='fixture',source_binding=binding,
            cancel_event=Event(),deadline_monotonic=float('inf'))
    request_id=str(uuid4())
    saved=call('apply_task_edit',{'payload':{'operation_type':'ChangeCrop','clip_id':'clip','fit_mode':'fit','crop_x':0.3,'crop_y':0.7,
        'request_id':request_id,'expected_timeline_version_id':s.base.id,'expected_timeline_sequence':s.base.sequence}})
    assert saved['ok'],saved
    assert s.repo.task_records.get_creation_task('ws',s.task.id).current_timeline_version_id!=s.base.id
    read=call('read_task_edit_request',{'request_id':request_id,'phase':'apply'})
    assert read['ok'] and read['value']['result']==saved['value'],read
    assert not call('read_task_edit_request',{'task_id':'other-task','request_id':request_id,'phase':'apply'})['ok']
    foreign_id=str(uuid4())
    s.repo.execution_records.claim_edit_request(s.task,s.member.member_id,foreign_id,'apply',{'_business_source':{
        'actor_identity':actor.identity_payload(),'assistant_turn_id':turn['id'],'input_id':'another-input','input_turn_id':turn['id']}})
    assert not call('read_task_edit_request',{'request_id':foreign_id,'phase':'apply'})['ok']
    authorization=s.repo.task_authorization_records.get_task_authorization('ws',s.task.id)
    s.repo.task_authorization_records.save_task_authorization(replace(authorization,revision=authorization.revision+1,revoked_at=datetime.now(timezone.utc)),
        expected_revision=authorization.revision)
    assert not call('read_task_edit_request',{'request_id':request_id,'phase':'apply'})['ok']


def test_edit_origin_queued_work_accepts_finished_turn_only_with_current_goal(metadata_http_state):
    from app.creation.editing.exact_preview_use_case import validate_edit_origin
    from app.creation_execution import CreationExecutionActor
    s=metadata_http_state
    conversations=ConversationRepository(s.repo.database_path)
    chat=conversations.create('ws',s.member.member_id,'task',s.task.id)
    conversations.save_draft(chat['id'],'ws',s.member.member_id,'继续完成这段修改',0)
    turn,_=conversations.create_turn_idempotent(chat['id'],'ws',s.member.member_id,'继续完成这段修改',str(uuid4()),1,
        {'kind':'task','task_id':s.task.id})
    actor=CreationExecutionActor('ws',s.member.member_id)
    source={**conversations.task_turn_source(turn['id'],'ws',s.member.member_id,s.task.id),
        'workspace_id':'ws','task_id':s.task.id,'member_id':s.member.member_id,
        'actor_identity':actor.identity_payload(),'assistant_turn_id':turn['id']}
    validate_edit_origin(conversations,source,actor)
    conversations.finish_turn(turn['id'],'completed','已排队',{})
    with pytest.raises(ValueError):
        validate_edit_origin(conversations,source,actor)
    goal={'workspace_id':'ws','task_id':s.task.id,'member_id':s.member.member_id,'original_turn_id':turn['id'],
        'current_turn_id':turn['id'],'status':'waiting_result','original_instruction':'继续完成这段修改'}
    with conversations._connect() as conn:
        conversations._write_goal(conn,{'id':turn['id']},goal)
    validate_edit_origin(conversations,source,actor)
    with conversations._connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        validate_edit_origin(conversations,source,actor,connection=conn)
        conversations._write_goal(conn,{'id':turn['id']},{**goal,'status':'stopped'})
        with pytest.raises(ValueError):
            validate_edit_origin(conversations,source,actor,connection=conn)


@pytest.mark.parametrize('phase',['apply','preview'])
def test_http_exact_journal_source_is_readable_from_business_after_head_advances(metadata_http_state,monkeypatch,phase):
    from threading import Event
    from app.creation_execution import CreationExecutionActor
    from app.creation.task_authorization import TaskAuthorizationUseCase
    from app.assistant.task_business import TaskBusinessRejected
    from app.creation.editing.metadata_use_case import EditPreviewRejected
    s=metadata_http_state
    conversations=ConversationRepository(s.repo.database_path)
    monkeypatch.setattr(main,'conversation_repo',conversations)
    chat=conversations.create('ws',s.member.member_id,'task',s.task.id)
    conversations.save_draft(chat['id'],'ws',s.member.member_id,'调整画幅并继续完成',0)
    turn,_=conversations.create_turn_idempotent(chat['id'],'ws',s.member.member_id,'调整画幅并继续完成',str(uuid4()),1,
        {'kind':'task','task_id':s.task.id,'target_snapshot':{'timeline_version_id':s.base.id,'timeline_sequence':s.base.sequence}})
    goal={'original_turn_id':turn['id'],'current_turn_id':turn['id'],'original_instruction':'调整画幅并继续完成',
        'workspace_id':'ws','member_id':s.member.member_id,'task_id':s.task.id,'conversation_id':chat['id'],
        'revision':0,'status':'running'}
    with conversations._connect() as conn:
        conversations._write_goal(conn,{'id':turn['id']},goal)
    actor=CreationExecutionActor('ws',s.member.member_id)
    authority=TaskAuthorizationUseCase(s.repo,lambda identity:'ready')
    granted=authority.ensure(s.task,actor,interactive=True)
    required=authority._requirements('ws',s.task.id)[1]
    s.repo.task_authorization_records.save_task_authorization(replace(granted,revision=granted.revision+1,
        resource_scope={**granted.resource_scope,'references':required['references']}),expected_revision=granted.revision)
    authority.bind_business_context(s.task,actor,goal,memory={})
    payload={'operation_type':'ChangeCanvas','aspect_ratio':'1:1','assistant_turn_id':turn['id'],
        'request_id':str(uuid4()),'expected_timeline_version_id':s.base.id,'expected_timeline_sequence':s.base.sequence}
    endpoint=s.url+'/edits/exact'+('/preview?draft=true' if phase=='preview' else '')
    forged=s.client.post(endpoint,json={**payload,'request_id':str(uuid4())},
        headers={'X-Assistant-Input-ID':'not-a-consumed-input'})
    assert forged.status_code==409,forged.text
    submitted=s.client.post(endpoint,json=payload)
    assert submitted.status_code==200,submitted.text
    if phase=='preview':
        from app.schemas import CreationTaskExactEditRequest
        case=main._exact_preview_use_case()
        case.apply(s.task,actor,CreationTaskExactEditRequest(operation_type='ChangeCrop',clip_id='clip',
            fit_mode='fit',crop_x=.3,crop_y=.7,request_id=uuid4(),expected_timeline_version_id=s.base.id,
            expected_timeline_sequence=s.base.sequence),identity=s.identity)
    current=s.repo.task_records.get_creation_task('ws',s.task.id)
    assert current.current_timeline_version_id!=s.base.id
    if phase == 'apply':
        from copy import deepcopy
        from starlette.requests import Request
        from app.assistant.edit_result_binding import AssistantEditResultBinding, EditResultRejected
        request = Request({'type':'http', 'headers':[(b'x-local-member-token', s.token.encode())]})
        locator = main._assistant_applied_edit_receipt(s.task.id, request, turn['id'], {
            'request_id':payload['request_id'], 'phase':'apply',
            'query_url':s.url+f"/assistant/edit-requests/{payload['request_id']}?phase=apply"})
        assert locator.result['operation']['result_version_id'] == current.current_timeline_version_id
        forged = deepcopy(locator.result)
        forged['operation']['result_version_id'] = 'not-the-committed-head'
        with pytest.raises(EditResultRejected, match='实际操作不一致'):
            AssistantEditResultBinding(s.repo, conversations).require_applied('ws', s.task.id, turn['id'],
                locator.model_copy(update={'result':forged}))
    business=main._task_business()
    business.authorizations=authority
    binding={'workspace_id':'ws','task_id':s.task.id,'member_id':s.member.member_id,'conversation_id':chat['id'],
        'turn_id':turn['id'],'input_id':None,'goal_revision':0,
        'task_version':{'timeline_version_id':s.base.id,'timeline_sequence':s.base.sequence}}
    from app.assistant.task_business_adapter import TaskBusinessAdapter
    result=TaskBusinessAdapter(business)('read_task_edit_request',{'request_id':payload['request_id'],'phase':phase},
        call_id='read-http',tool_call_id='read-http',source_binding=binding,cancel_event=Event(),deadline_monotonic=float('inf'))
    assert result['ok'] and result['value']['result']==submitted.json(),result
    from app.assistant_goal_continuation import GoalResultProjection
    event_id,_=GoalResultProjection(s.repo,conversations).request_claim(current,s.member.member_id,payload['request_id'],phase)
    with pytest.raises(PermissionError):
        main._exact_preview_use_case().read_request_source(current,event_id,replace(actor,member_id='other-actor'))
    with pytest.raises(TaskBusinessRejected):
        business.execute('read_task_edit_request',{'request_id':payload['request_id'],'phase':phase},actor,current,
            {**goal,'source_input_id':'another-input','source_input_turn_id':turn['id']},{},{},None)
    legacy_id=str(uuid4())
    legacy_event,_=s.repo.execution_records.claim_edit_request(current,s.member.member_id,legacy_id,phase,{'request_id':legacy_id})
    s.repo.execution_records.save_edit_request_result(current,legacy_event,status_code=200,response={'original_result':'preserved'})
    with pytest.raises(EditPreviewRejected) as unknown:
        business.execute('read_task_edit_request',{'request_id':legacy_id,'phase':phase},actor,current,goal,{},{},None)
    assert unknown.value.detail['submission_effect']=='unknown'
    assert s.repo.execution_records.read_edit_request_result(current,legacy_event)=={'status_code':200,'response':{'original_result':'preserved'}}
    gap_payload={**payload,'request_id':str(uuid4())}
    gap_inputs={**gap_payload,**({'_draft':True} if phase=='preview' else {})}
    gap_event,_=s.repo.execution_records.claim_edit_request(current,s.member.member_id,gap_payload['request_id'],phase,gap_inputs)
    gap=s.client.post(endpoint,json=gap_payload)
    assert gap.status_code==409 and gap.json()['detail']['submission_effect']=='unknown',gap.text
    with pytest.raises(KeyError):
        s.repo.execution_records.get_task_event('ws',gap_event+'_source')
    assert s.repo.execution_records.read_edit_request_result(current,gap_event) is None
    conversations.finish_turn(turn['id'],'completed','原请求已提交',{})
    foreign_input=s.client.post(endpoint,json=payload,headers={'X-Assistant-Input-ID':'another-input'})
    assert foreign_input.status_code==403,foreign_input.text
    replay=s.client.post(endpoint,json=payload)
    assert replay.status_code==200 and replay.json()==submitted.json(),replay.text
    assert s.repo.task_records.get_creation_task('ws',s.task.id).current_timeline_version_id==current.current_timeline_version_id


    from fastapi import Request
    request = Request({'type': 'http', 'headers': [(b'x-local-member-token', s.token.encode())]})
    main._resolve_assistant_edit_request(s.task.id, request, turn['id'], {
        'request_id': payload['request_id'], 'phase': phase,
        'query_url': f"{s.url}/assistant/edit-requests/{payload['request_id']}?phase={phase}"})
    candidate = next(item for item in s.repo.execution_records.assistant_business_candidates()
        if item['kind'] == 'request' and item['request']['locator']['request_id'] == payload['request_id'])
    original_result = s.repo.execution_records.get_task_event('ws', event_id + '_result')
    # Match the fixture's local namespace while retaining real member and owner checks.
    monkeypatch.setattr(main, 'LEGACY_WORKSPACE_ID', 'ws')
    monkeypatch.setattr(main, '_goal_continuation_service', None)
    goal_service = main._goal_service()
    real_observe = goal_service.observe_business_result
    real_wake = main._wake_assistant_continuations
    publication_order = []
    def observe_committed(source_turn_id, event):
        published = conversations.get_turn(source_turn_id)
        assert any(item.get('event_id') == candidate['event_id'] for item in published['events'])
        assert s.repo.execution_records.get_task_event('ws', candidate['event_id']).event_type == 'assistant_business_projected'
        publication_order.append('observe')
        return real_observe(source_turn_id, event)
    def wake_after_observe():
        assert publication_order == ['observe']
        publication_order.append('wake')
        real_wake()
    monkeypatch.setattr(goal_service, 'observe_business_result', observe_committed)
    monkeypatch.setattr(main, '_wake_assistant_continuations', wake_after_observe)
    with s.repo._connect() as connection:
        connection.execute('DELETE FROM task_events WHERE id=?', (event_id + '_result',))
    before_unknown = conversations.get_turn(turn['id'])
    assert main._assistant_business_projector()(candidate) is False
    assert conversations.get_turn(turn['id']) == before_unknown
    assert s.repo.execution_records.read_edit_request_result(s.task, event_id) is None
    with pytest.raises(KeyError):
        s.repo.execution_records.get_task_event('ws', candidate['event_id'])
    assert publication_order == []
    s.repo.execution_records.save_edit_request_result(current, event_id,
        status_code=original_result.payload['status_code'], response=original_result.payload['response'])
    assert main._assistant_business_projector()(candidate) is True
    assert publication_order == ['observe', 'wake']
    published = ConversationRepository(conversations.database_path).get_turn(turn['id'])
    assert len([item for item in published['events'] if item.get('event_id') == candidate['event_id']]) == 1
    locator = published['result']['response']['edit_request']
    assert locator['request_id'] == payload['request_id'] and locator['phase'] == phase
    assert locator['status'] == 'recorded'
    assert [main._assistant_business_projector()(item) for item in s.repo.execution_records.assistant_business_candidates()
        if item['kind'] == 'request' and item['id'] == candidate['id']] == []
    assert ConversationRepository(conversations.database_path).get_turn(turn['id']) == published
    assert publication_order == ['observe', 'wake']


def _bootstrap_input(s, bootstrap):
    from copy import deepcopy
    from app.creation.contracts import TimelineVersion
    from app.montage import creation_task_montage_plan_to_payload
    creation_plan=replace(s.repo.plan_records.get_creation_plan('ws',s.task.plan_id),id='bootstrap-plan')
    seeded_task=replace(s.task,id='bootstrap-task',plan_id=creation_plan.id,current_timeline_version_id=None,
        montage_plan_id=None)
    s.repo.plan_confirmation.confirm_creation_plan(creation_plan,seeded_task,verified_owner_user_id=s.member.member_id)
    montage=deepcopy(s.plan)
    montage.id='bootstrap-montage'
    montage.task_id=seeded_task.id
    s.repo.montage_plan_adoption.save_creation_task_montage_plan('ws',seeded_task.id,montage.id,creation_task_montage_plan_to_payload(montage))
    if bootstrap=='missing_montage':
        s.repo.timeline_records.create_timeline_version(TimelineVersion(id='bootstrap-input',workspace_id='ws',task_id=seeded_task.id,sequence=1,
            parent_version_id=None,created_by_operation_id=None,snapshot={}),
            expected_current_version_id=None)
    task=s.repo.task_records.get_creation_task('ws',seeded_task.id)
    return task,montage


@pytest.mark.parametrize('bootstrap',['no_timeline','missing_montage'])
@pytest.mark.parametrize('invalidation',['revoked','stopped','head_advanced'])
def test_bootstrap_revalidates_real_transaction_before_creating_a_version(metadata_http_state,monkeypatch,bootstrap,invalidation):
    from datetime import datetime,timezone
    from app.creation_execution import CreationExecutionActor
    from app.creation.task_authorization import TaskAuthorizationUseCase
    from app.schemas import CreationTaskExactEditRequest
    s=metadata_http_state
    from app.creation.contracts import TimelineVersion
    task,montage=_bootstrap_input(s,bootstrap)
    conversations=ConversationRepository(s.repo.database_path)
    monkeypatch.setattr(main,'conversation_repo',conversations)
    chat=conversations.create('ws',s.member.member_id,'task',task.id)
    conversations.save_draft(chat['id'],'ws',s.member.member_id,'调整画幅',0)
    expected_sequence=0 if bootstrap=='no_timeline' else s.base.sequence
    turn,_=conversations.create_turn_idempotent(chat['id'],'ws',s.member.member_id,'调整画幅',str(uuid4()),1,
        {'kind':'task','task_id':task.id,'target_snapshot':{'timeline_version_id':task.current_timeline_version_id,
            'timeline_sequence':expected_sequence}})
    actor=CreationExecutionActor('ws',s.member.member_id)
    authority=TaskAuthorizationUseCase(s.repo,lambda identity:'ready')
    authorization=authority.ensure(task,actor,interactive=True)
    assert authority.status('ws',task.id,check_scope=False)=='valid',authorization
    def guard(conn):
        assert conn.in_transaction
        if authority.status('ws',task.id,operation='task_goal',connection=conn,check_scope=False)!='valid':
            raise PermissionError('原授权已撤销')
    case=main._exact_preview_use_case(write_guard=guard)
    payload=CreationTaskExactEditRequest(operation_type='ChangeCanvas',aspect_ratio='1:1',assistant_turn_id=turn['id'],
        request_id=uuid4(),expected_timeline_version_id=task.current_timeline_version_id,expected_timeline_sequence=expected_sequence)
    _,source=case._source(task,payload,s.identity,actor,None)
    if invalidation=='revoked':
        s.repo.task_authorization_records.save_task_authorization(replace(authorization,revision=authorization.revision+1,revoked_at=datetime.now(timezone.utc)),
            expected_revision=authorization.revision)
    elif invalidation=='stopped':
        goal={'workspace_id':'ws','task_id':task.id,'member_id':s.member.member_id,'original_turn_id':turn['id'],
            'current_turn_id':turn['id'],'status':'stopped'}
        with conversations._connect() as conn:
            conversations._write_goal(conn,{'id':turn['id']},goal)
    else:
        s.repo.timeline_records.create_timeline_version(TimelineVersion(id='concurrent-head',workspace_id='ws',task_id=task.id,
            sequence=expected_sequence+1,parent_version_id=task.current_timeline_version_id,created_by_operation_id=None,snapshot={}),
            expected_current_version_id=task.current_timeline_version_id)
    before_head=s.repo.task_records.get_creation_task('ws',task.id).current_timeline_version_id
    with s.repo._connect() as conn:
        before=[tuple(row) for row in conn.execute('SELECT * FROM timeline_versions ORDER BY id')]
        montage_before=[tuple(row) for row in conn.execute('SELECT * FROM creation_task_montage_plans ORDER BY id')]
    with pytest.raises((PermissionError,ValueError)):
        case.metadata.ensure_montage_base('ws',task,montage,source=source)
    with s.repo._connect() as conn:
        assert [tuple(row) for row in conn.execute('SELECT * FROM timeline_versions ORDER BY id')]==before
        assert [tuple(row) for row in conn.execute('SELECT * FROM creation_task_montage_plans ORDER BY id')]==montage_before
    assert s.repo.task_records.get_creation_task('ws',task.id).current_timeline_version_id==before_head


@pytest.mark.parametrize('authorization_state',['revoked','expired','wrong_identity','unverified','missing_assistant','manual'])
def test_http_bootstrap_without_write_guard_checks_existing_authority(metadata_http_state,monkeypatch,authorization_state):
    from datetime import datetime,timedelta,timezone
    from app.creation_execution import CreationExecutionActor
    from app.creation.task_authorization import TaskAuthorizationUseCase
    s=metadata_http_state
    task,_=_bootstrap_input(s,'no_timeline')
    actor=CreationExecutionActor('ws',s.member.member_id)
    conversations=ConversationRepository(s.repo.database_path)
    monkeypatch.setattr(main,'conversation_repo',conversations)
    assistant={}
    if authorization_state!='manual':
        chat=conversations.create('ws',s.member.member_id,'task',task.id)
        conversations.save_draft(chat['id'],'ws',s.member.member_id,'调整画幅',0)
        turn,_=conversations.create_turn_idempotent(chat['id'],'ws',s.member.member_id,'调整画幅',str(uuid4()),1,
            {'kind':'task','task_id':task.id,'target_snapshot':{'timeline_version_id':None,'timeline_sequence':0}})
        assistant={'assistant_turn_id':turn['id']}
    authority=TaskAuthorizationUseCase(s.repo,lambda identity:'ready')
    if authorization_state not in {'manual','missing_assistant'}:
        authorization=authority.ensure(task,actor,interactive=True)
        now=datetime.now(timezone.utc)
        changes={'revision':authorization.revision+1}
        if authorization_state=='revoked':
            changes['revoked_at']=now
        elif authorization_state=='expired':
            changes['expires_at']=now-timedelta(seconds=1)
        elif authorization_state=='unverified':
            changes['expires_at']=None
        else:
            changes['identity']={**authorization.identity,'member_id':'another-member'}
        s.repo.task_authorization_records.save_task_authorization(replace(authorization,**changes),expected_revision=authorization.revision)
    case=main._exact_preview_use_case()
    assert case.metadata.write_guard is None
    original_status=case.metadata.task_authorizations.status
    def status(workspace_id,task_id,**options):
        assert options['connection'].in_transaction
        assert options['identity']==authority.identity(actor)
        assert options['check_scope'] is False and 'operation' not in options
        return original_status(workspace_id,task_id,**options)
    monkeypatch.setattr(case.metadata.task_authorizations,'status',status)
    monkeypatch.setattr(main,'_exact_preview_use_case',lambda *args,**kwargs:case)
    monkeypatch.setattr(main,'_verify_creation_identity',lambda *_:pytest.fail('内容bootstrap不能请求设备生成许可'))
    with s.repo._connect() as conn:
        before=[tuple(row) for row in conn.execute('SELECT * FROM timeline_versions ORDER BY id')]
    response=s.client.post(f'/api/creation-tasks/{task.id}/edits/exact/preview?draft=true',json={
        'operation_type':'ChangeCanvas','aspect_ratio':'1:1','request_id':str(uuid4()),
        'expected_timeline_version_id':None,'expected_timeline_sequence':0,**assistant})
    current=s.repo.task_records.get_creation_task('ws',task.id)
    if authorization_state=='manual':
        assert response.status_code==200,response.text
        assert current.current_timeline_version_id is not None
        assert s.repo.task_authorization_records.get_task_authorization('ws',task.id) is None
    else:
        assert response.status_code==403,response.text
        with s.repo._connect() as conn:
            assert [tuple(row) for row in conn.execute('SELECT * FROM timeline_versions ORDER BY id')]==before
        assert current.current_timeline_version_id is None


def test_standalone_subtitle_context_is_bounded_to_exact_current_input():
    from app.assistant.subtitle_completion import standalone_subtitle_context

    version = dict(timeline_version_id="v2", timeline_sequence=2)
    track = dict(timeline_version_id="v2", status="valid", style={"position": "top"}, cue_count=1,
                 cues=[{"text": "旧文字"}])
    facts = dict(task_id="t", current_timeline_version_id="v2", timeline_sequence=2, clips=[], audio_tracks=[],
                 subtitle_tracks=[track], subtitle_track_count=1, _edit_capabilities=dict(
                     **version, task_id="t", direct_apply={"operations": [
                         {"operation_type": "UpdateSubtitleCue", "available": True}]}))
    request = "把顶部字幕改成「新文字」，其他不变。"
    assert standalone_subtitle_context(request, facts, version)
    for other in [request + "然后导出", "把刚才那句改成「新文字」", "把字幕改成新文字", "把底部字幕改成「新文字」"]:
        assert not standalone_subtitle_context(other, facts, version)
    assert not standalone_subtitle_context(request, facts, {**version, "timeline_sequence": 1})
    for overrides in ({"subtitle_track_count": 2}, {"selected_refs": ["clip:1"]}, {"_edit_capabilities": {}}):
        assert not standalone_subtitle_context(request, {**facts, **overrides}, version)


@pytest.mark.parametrize("metadata_http_state", ["local"], indirect=True)
def test_local_command_turn_saves_replays_without_provider(metadata_http_state, tmp_path, monkeypatch):
    state = metadata_http_state
    chat_repo = seed_direct_editor(state, tmp_path, monkeypatch, True)
    def forbidden(*args, **kwargs):
        pytest.fail("a complete local edit must not launch the model or its continuation")

    monkeypatch.setattr(main, 'run_task_turn', forbidden)
    monkeypatch.setattr(main, '_workspace_settings_for', forbidden)
    monkeypatch.setattr(chat_repo, 'register_task_goal', forbidden)
    chat_id = chat_repo.create('local', state.member.member_id, 'task', state.task.id)['id']
    url = state.url + '/assistant/turn'
    for i, text in enumerate(['第一轮文字', '第二轮文字，准备出片']):
        msg = f'把当前字幕改为「{text}」并直接保存。其他不变。'
        task = state.repo.task_records.get_creation_task('local', state.task.id)
        draft = chat_repo.get(chat_id, 'local', state.member.member_id)
        draft = chat_repo.save_draft(chat_id, 'local', state.member.member_id, msg, draft['draft_version'])
        payload = dict(conversation_id=chat_id, client_request_id=str(uuid4()), message=msg,
                       expected_draft_version=draft['draft_version'], expected_reference_version=0,
                       expected_timeline_version_id=task.current_timeline_version_id,
                       expected_timeline_sequence=2+i, context_stage='montage', local_only=bool(i))
        if i == 0:
            payload['llm_connection'] = {'connection_id': 'deepseek', 'model': 'deepseek-flash', 'revision': 'a'*64}
            monkeypatch.setattr(main, 'resolve_llm_connection', forbidden)
        response = state.client.post(url, json=payload)
        assert response.status_code == 200, response.text
        result = response.json()
        assert result['provider'] == 'local' and result['timeline_action'] == 'apply'
        turn_id = result['turn_id']
        saved = chat_repo.get_turn(turn_id)['result']['completed_local_edit']
        assert saved['text_after'] == text
        assert saved['base_version_id'] == task.current_timeline_version_id
        assert chat_repo.get_task_goal(turn_id) is None
        store = state.repo.agent_run_records
        run = store.find_agent_run_by_idempotency_key(f'assistant-turn:{turn_id}')
        assert run.state == 'succeeded'
        assert not any(e.event_type.startswith('model.') for e in store.list_events('local', run.id))
        assert state.client.post(url, json=payload).json() == result
        assert state.repo.task_records.get_creation_task('local', state.task.id).current_timeline_version_id == saved['result_version_id']
    main._reconcile_assistant_business_results()
    assert main._goal_service().reconcile() == 0
    msg = '把字幕改为「第三句」，然后导出成片'
    draft = chat_repo.get(chat_id, 'local', state.member.member_id)
    draft = chat_repo.save_draft(chat_id, 'local', state.member.member_id, msg, draft['draft_version'])
    payload.update(client_request_id=str(uuid4()), message=msg, expected_draft_version=draft['draft_version'],
                   expected_timeline_version_id=saved['result_version_id'], expected_timeline_sequence=4)
    rejected = state.client.post(url, json=payload)
    assert rejected.status_code == 422 and rejected.json()['detail']['submission_effect'] == 'not_submitted'
    stream = state.client.post(url, headers={'Accept': 'text/event-stream'}, json=payload)
    events = [json.loads(line[5:]) for line in stream.text.splitlines() if line.startswith('data:')]
    assert not any(event['type'] == 'turn_started' for event in events)
    assert events[-1]['failure'] == {'code': 'local_edit_not_resolved', 'submission_effect': 'not_submitted'}
    assert chat_repo.get(chat_id, 'local', state.member.member_id)['draft_version'] == draft['draft_version']


@pytest.mark.parametrize("metadata_http_state", ["local"], indirect=True)
def test_local_command_requires_number_for_two_cues(metadata_http_state, tmp_path, monkeypatch):
    state = metadata_http_state
    cue = state.track.cues[0]
    state.track = replace(state.track, cues=[replace(cue, end_seconds=2),
        replace(cue, id='second-cue', start_seconds=2, text='第二条旧字幕')])
    montage = state.base.snapshot['montage']
    original, = montage['cues']
    cues = [dict(original, id=item.id, text=item.text,
                 duration_seconds=item.end_seconds - item.start_seconds) for item in state.track.cues]
    state.base = replace(state.base, snapshot={**state.base.snapshot, 'montage': dict(montage, cues=cues)})
    chat_repo = seed_direct_editor(state, tmp_path, monkeypatch, True)
    chat = chat_repo.create('local', state.member.member_id, 'task', state.task.id)
    url = state.url + '/assistant/turn'
    for target in ('当前字幕', '第0条字幕', '第3条字幕', '第二条字幕'):
        msg = f'把{target}改为「第二句新文字」，其他不变。'
        chat = chat_repo.save_draft(chat['id'], 'local', state.member.member_id, msg, chat['draft_version'])
        res = state.client.post(url, json=dict(conversation_id=chat['id'], client_request_id=str(uuid4()),
            message=msg, expected_draft_version=chat['draft_version'], expected_reference_version=0,
            expected_timeline_version_id=state.base.id, expected_timeline_sequence=2,
            context_stage='subtitle_cover', local_only=True))
        if target != '第二条字幕':
            error = 'local_edit_not_resolved' if target == '当前字幕' else 'local_edit_invalid_parameters'
            assert res.status_code == 422 and res.json()['detail']['error'] == error, res.text
            assert res.json()['detail']['submission_effect'] == 'not_submitted'
    assert res.status_code == 200, res.text
    saved = chat_repo.get_turn(res.json()['turn_id'])['result']['completed_local_edit']
    assert saved['target_id'] == 'second-cue'
    track, = state.repo.subtitle_records.list_subtitle_tracks('local', state.task.id,
        timeline_version_id=saved['result_version_id'])
    assert track.cues == [state.track.cues[0], replace(state.track.cues[1], text='第二句新文字')]


@pytest.mark.parametrize("metadata_http_state", ["local"], indirect=True)
@pytest.mark.parametrize("command,patch", [
    ("把字幕移到顶部", {"position": "top"}),
    ("字幕字号改为36", {"font_size": 36}),
    ("把字幕文字颜色改为蓝色", {"primary_color": "#3388FF"}),
    ("字幕背景透明度设为80%", {"background_opacity": 0.2}),
    ("去掉字幕描边", {"stroke_width": 0}),
])
def test_local_command_subtitle_style_preserves_content_and_skips_repeated_edits(
        metadata_http_state, tmp_path, monkeypatch, command, patch):
    state = metadata_http_state
    state.track = replace(state.track, style={**state.track.style, 'position': 'bottom'})
    repo = seed_direct_editor(state, tmp_path, monkeypatch, True)
    chat_id = repo.create('local', state.member.member_id, 'task', state.task.id)['id']

    def forbidden(*args, **kwargs):
        pytest.fail('a precise subtitle change must not start a model or a continuation')

    monkeypatch.setattr(main, 'run_task_turn', forbidden)
    monkeypatch.setattr(main, '_workspace_settings_for', forbidden)
    monkeypatch.setattr(repo, 'register_task_goal', forbidden)
    url = state.url + '/assistant/turn'

    def send(message, version, *, local_only=False):
        draft = repo.get(chat_id, 'local', state.member.member_id)
        draft = repo.save_draft(chat_id, 'local', state.member.member_id, message, draft['draft_version'])
        payload = dict(conversation_id=chat_id, client_request_id=str(uuid4()), message=message,
                       expected_draft_version=draft['draft_version'], expected_reference_version=0,
                       expected_timeline_version_id=version.id, expected_timeline_sequence=version.sequence,
                       context_stage='montage', local_only=local_only)
        return state.client.post(url, json=payload), payload

    response, original = send(command, state.base)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['provider'] == 'local' and result['timeline_action'] == 'apply'
    saved = repo.get_turn(result['turn_id'])['result']['completed_local_edit']
    if 'position' in patch:
        assert saved['position'] == 'top'
    else:
        assert saved['scope'] == 'subtitle_style' and saved['style'] == patch
    after = state.repo.timeline_records.get_timeline_version('local', saved['result_version_id'])
    track, = state.repo.subtitle_records.list_subtitle_tracks('local', state.task.id, timeline_version_id=after.id)
    assert track.cues == state.track.cues and track.style == {**state.track.style, **patch}
    assert state.client.post(url, json=original).json() == result

    def committed_versions(turn_id):
        store = state.repo.agent_run_records
        run = store.find_agent_run_by_idempotency_key(f'assistant-turn:{turn_id}')
        assert run.state == 'succeeded' and run.current_timeline_version_id == after.id
        events = store.list_events('local', run.id)
        assert not any(event.event_type.startswith('model.') for event in events)
        return [event.refs['timeline_version_id'] for event in events if event.event_type == 'timeline.committed']

    assert committed_versions(result['turn_id']) == [after.id]
    for message in (command, f'把字幕改成「{track.cues[0].text}」'):
        repeated, _ = send(message, after)
        assert repeated.status_code == 200, repeated.text
        same = repeated.json()
        assert same['provider'] == 'local' and not same['timeline_action'] and not same['edit_request']
        assert repo.get_turn(same['turn_id'])['result']['local_unchanged']['timeline_version_id'] == after.id
        assert committed_versions(same['turn_id']) == []
    mixed, _ = send('把字幕移到底部，然后出片', after, local_only=True)
    assert mixed.status_code == 422 and mixed.json()['detail']['submission_effect'] == 'not_submitted'
    invalid, rejected = send('字幕描边宽度设为13', after)
    assert invalid.status_code == 422 and invalid.json()['detail']['error'] == 'local_edit_invalid_style'
    if 'stroke_width' in patch:
        stream = state.client.post(url, headers={'Accept': 'text/event-stream'}, json=rejected)
        events = [json.loads(line[5:]) for line in stream.text.splitlines() if line.startswith('data:')]
        assert not any(event['type'] == 'turn_started' for event in events)
        assert events[-1]['failure'] == {'code': 'local_edit_invalid_style', 'submission_effect': 'not_submitted'}
    assert repo.get(chat_id, 'local', state.member.member_id)['draft_text'] == '字幕描边宽度设为13'
    assert state.repo.task_records.get_creation_task('local', state.task.id).current_timeline_version_id == after.id


@pytest.mark.parametrize("metadata_http_state", ["local"], indirect=True)
def test_fixed_commands_use_one_edit_journal_without_pi(metadata_http_state, tmp_path, monkeypatch):
    state = metadata_http_state
    montage = state.base.snapshot['montage']
    first, = montage['clips']
    state.base = replace(state.base, snapshot={**state.base.snapshot, 'montage': {
        **montage, 'low_confidence_clip_count': 1, 'clips': [
            dict(first, source_end_seconds=2, timeline_end_seconds=2, needs_confirmation=True),
            dict(first, id='second', source_start_seconds=2, timeline_start_seconds=2, transition_in_seconds=.3),
        ],
    }})
    chat = seed_direct_editor(state, tmp_path, monkeypatch, True)
    member = state.member.member_id
    chat_id = chat.create('local', member, 'task', state.task.id)['id']
    runs = state.repo.agent_run_records
    version = state.base

    def forbidden(*args, **kwargs):
        pytest.fail('fixed commands must not read model settings, invoke Pi or register a goal')

    monkeypatch.setattr(main, '_workspace_settings_for', forbidden)
    monkeypatch.setattr(main, 'run_task_turn', forbidden)
    monkeypatch.setattr(chat, 'register_task_goal', forbidden)
    monkeypatch.setattr(subprocess, 'Popen', forbidden)
    url = state.url + '/assistant/turn'

    def prepare(message, *, local_only=False):
        draft = chat.get(chat_id, 'local', member)
        draft = chat.save_draft(chat_id, 'local', member, message, draft['draft_version'])
        return dict(message=message, conversation_id=chat_id, client_request_id=str(uuid4()),
                    expected_draft_version=draft['draft_version'], expected_reference_version=0,
                    expected_timeline_version_id=version.id, expected_timeline_sequence=version.sequence,
                    context_stage='montage', local_only=local_only)

    for message, kind in [('改成横版，保留完整画面', 'ChangeCanvas'), ('锁定第1个镜头', 'SetClipLock'),
                          ('解锁第1个镜头', 'SetClipLock'), ('镜头1改为填充画面', 'ChangeCrop'),
                          ('把第一个镜头改为填充画面，水平30%，垂直70%', 'ChangeCrop'),
                          ('把第一个镜头标记为已确认', 'ConfirmClip'), ('第二个镜头入场改为硬切', 'SetClipTransition'),
                          ('把第一个镜头的画面速度设为0.5倍', 'ChangeClipSpeed'),
                          ('把第一个镜头的原片起点设为1秒', 'TrimClip'),
                          ('关闭字幕', 'ConfigureSubtitleTrack'), ('只显示中文字幕', 'ConfigureSubtitleTrack')]:
        original = prepare(message)
        response = state.client.post(url, json=original)
        assert response.status_code == 200, (message, response.text[:300])
        result = response.json()
        assert result['provider'] == 'local' and result['timeline_action'] == 'apply'
        proof = chat.get_turn(result['turn_id'])['result']['completed_local_edit']
        assert proof['base_version_id'] == version.id and proof['action']['operation_type'] == kind
        assert proof['summary'] == result['reply']
        if kind in ('ConfirmClip', 'SetClipTransition', 'ChangeClipSpeed', 'TrimClip'):
            cold = ConversationRepository(state.repo.database_path)
            assert cold.get_turn(result['turn_id'])['result']['completed_local_edit'] == proof
        assert state.client.post(url, json=original).json() == result
        head = state.repo.task_records.get_creation_task('local', state.task.id).current_timeline_version_id
        version = state.repo.timeline_records.get_timeline_version('local', head)
        assert (version.parent_version_id, version.id) == (proof['base_version_id'], proof['result_version_id'])
        clip, second = version.snapshot['montage']['clips']
        assert version.snapshot['montage']['aspect_ratio'] == '16:9'
        assert clip['locked'] == message.startswith('锁定')
        if message.startswith('把第一个镜头改为填充'):
            assert (clip['fit_mode'], clip['crop_x'], clip['crop_y']) == ('fill', .3, .7)
        if kind == 'ConfirmClip':
            assert not clip['needs_confirmation'] and not version.snapshot['montage']['low_confidence_clip_count']
        if kind in ('ChangeClipSpeed', 'TrimClip'):
            assert (clip['timeline_start_seconds'], clip['timeline_end_seconds']) == (0, 2)
            assert (clip['source_start_seconds'], clip['source_end_seconds']) == (
                (0, 1) if kind == 'ChangeClipSpeed' else (1, 2))
        if kind == 'SetClipTransition':
            assert (clip['timeline_end_seconds'], second['timeline_start_seconds'], second['transition_in_seconds']) == (2, 2, 0)
        if kind == 'ConfigureSubtitleTrack':
            track, = state.repo.subtitle_records.list_subtitle_tracks('local', state.task.id, timeline_version_id=head)
            assert track.style['enabled'] == (message != '关闭字幕')
        equivalent = message.replace('第1个镜头', '第一个镜头').replace('镜头1', '镜头一')
        repeat = state.client.post(url, json=prepare(equivalent, local_only=True)).json()
        assert not repeat['timeline_action'] and not repeat['edit_request']
        for turn, commits in ((result, 1), (repeat, 0)):
            run = runs.find_agent_run_by_idempotency_key('assistant-turn:' + turn['turn_id'])
            assert run.state == 'succeeded' and not run.current_job_id
            events = [e.event_type for e in runs.list_events('local', run.id)]
            assert 'model.requested' not in events and events.count('timeline.committed') == commits

    out_of_range = '把第一个镜头的原片起点设为99999秒'
    response = state.client.post(url, json=prepare(out_of_range), headers={'Accept': 'text/event-stream'})
    events = [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith('data:')]
    assert events[-1]['failure'] == {'code': 'local_edit_source_range', 'submission_effect': 'not_submitted'}
    assert not any(e['type'] == 'turn_started' for e in events)
    assert chat.get(chat_id, 'local', member)['draft_text'] == out_of_range

    for message in ('改成竖版，先导出，保留完整画面', '锁定第1个镜头并制作', '先预览改成横版', '改得自然一点',
                    '请确认第1个镜头', '把第一个镜头标记为已确认并出片', '先预览第二个镜头入场改为硬切',
                    '把第一个镜头的画面速度设为2倍，随后出片', '把第一个镜头加速', '先预览第一个镜头的原片起点设为2秒',
                    '把第九条字幕改成“测试”，然后制作',
                    '把背景音乐降低 6 分贝，告诉我调整前后的配音音量'):
        response = state.client.post(url, json=prepare(message, local_only=True))
        assert response.status_code == 422 and response.json()['detail']['error'] == 'local_edit_not_resolved'
    operations = state.repo.edit_records.list_edit_operations('local', state.task.id)
    jobs = state.repo.job_records.list_job_runs('local', state.task.id)
    for message in ('锁定第999个镜头', '只显示英文字幕', '改成 2:1', '锁定第1000000个镜头', '第1个镜头和第99个镜头交换',
                    '把第一个镜头改为填充画面，水平110%，垂直70%', '第九个镜头标记为已确认', '第一个镜头入场改为硬切',
                    '第一个镜头的画面速度设为5倍', '第一个镜头的原片起点设为-1秒', '把背景音乐降低 6 分贝'):
        payload = prepare(message)
        response = state.client.post(url, json=payload, headers={'Accept': 'text/event-stream'})
        events = [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith('data:')]
        assert not any(e['type'] == 'turn_started' for e in events), message
        assert events[-1]['failure'] == {'code': 'local_edit_invalid_parameters', 'submission_effect': 'not_submitted'}, message
        assert chat.get(chat_id, 'local', member)['draft_text'] == message
    assert state.repo.task_records.get_creation_task('local', state.task.id).current_timeline_version_id == version.id
    assert state.repo.edit_records.list_edit_operations('local', state.task.id) == operations
    assert state.repo.job_records.list_job_runs('local', state.task.id) == jobs

    # An actual root refusal has already consumed a turn. It must neither
    # masquerade as an unsent prompt nor invite automatic replay.
    from app.creation.editing.exact_preview_use_case import ExactPreviewUseCase
    from app.creation.editing.metadata_use_case import EditPreviewRejected

    def deny(*args, **kwargs):
        raise EditPreviewRejected(409, {'error': 'edit_media_authorization_rejected',
                                         'submission_effect': 'rejected', 'reason': 'private-path'})

    monkeypatch.setattr(ExactPreviewUseCase, 'apply', deny)
    payload = prepare('锁定第1个镜头')
    response = state.client.post(url, json=payload, headers={'Accept': 'text/event-stream'})
    receipt = chat.get_request_receipt(payload['client_request_id'], chat_id, 'local', member)
    turn = chat.get_turn(receipt['turn_id'])
    assert turn['status'] == 'failed' and receipt['outcome'] == 'consumed'
    assert turn['result']['failure_cause'] == 'edit_media_authorization_rejected'
    assert '未保存' in turn['result']['message'] and 'private-path' not in response.text
    assert state.repo.task_records.get_creation_task('local', state.task.id).current_timeline_version_id == version.id


def test_fixed_operations_cover_exact_edit_schema():
    from app.creation.editing.fixed_edit_policy import EXACT_EDIT_POLICY, fixed_edit_rule
    from app.schemas import EXACT_EDIT_FIELDS

    from app.creation.editing.bound_commands import BOUND_FORMS

    assert set(EXACT_EDIT_POLICY) == set(EXACT_EDIT_FIELDS)
    assert BOUND_FORMS.keys() == {op for op, policy in EXACT_EDIT_POLICY.items()
                                  if any(rule.journal == 'bound' for rule in policy.forms)}
    for operation, policy in EXACT_EDIT_POLICY.items():
        assert policy.required <= EXACT_EDIT_FIELDS[operation]
        if not policy.forms:
            assert fixed_edit_rule({'operation_type': operation, **dict.fromkeys(EXACT_EDIT_FIELDS[operation])}) is None
            continue
        for rule in policy.forms:
            assert rule.fields <= EXACT_EDIT_FIELDS[operation]
            action = {'operation_type': operation, **dict.fromkeys(rule.fields)}
            assert fixed_edit_rule(action) is rule
            assert fixed_edit_rule(action, admission=True) is (None if rule.readback_only else rule)
            assert fixed_edit_rule({**action, 'unexpected': None}) is None


@pytest.mark.parametrize("metadata_http_state", ["local"], indirect=True)
def test_local_cover_needs_confirmation_before_any_media(metadata_http_state, tmp_path, monkeypatch):
    state = metadata_http_state
    repo = seed_direct_editor(state, tmp_path, monkeypatch, True)

    def forbidden(*args, **kwargs):
        pytest.fail('a cover proposal must not use a model, create a continuation or start media')

    monkeypatch.setattr(main, 'run_task_turn', forbidden)
    monkeypatch.setattr(main, '_workspace_settings_for', forbidden)
    monkeypatch.setattr(main, '_creation_runtime', forbidden)
    monkeypatch.setattr(repo, 'register_task_goal', forbidden)
    scope = ('local', state.member.member_id)
    chat = repo.create(*scope, 'task', state.task.id)
    message = '从成片第1秒的画面生成封面，标题为“第一天”，标题在中部'
    draft = repo.save_draft(chat['id'], *scope, message, chat['draft_version'])
    payload = dict(conversation_id=chat['id'], client_request_id=str(uuid4()), message=message,
                   expected_draft_version=draft['draft_version'], expected_reference_version=0,
                   expected_timeline_version_id=state.base.id, expected_timeline_sequence=state.base.sequence,
                   context_stage='montage')
    url = state.url + '/assistant/turn'
    response = state.client.post(url, json=payload)
    assert response.status_code == 200, response.text[:500]
    result = response.json()
    proposal = result['edit_preview']['proposal']
    assert result['provider'] == 'local' and proposal['status'] == 'proposed'
    assert proposal['operation']['operation_type'] == 'GenerateCoverFromFrame'
    assert state.client.post(url, json=payload).json() == result
    assert state.repo.task_records.get_creation_task('local', state.task.id).current_timeline_version_id == state.base.id
    assert not state.repo.job_records.list_job_runs('local', state.task.id)
