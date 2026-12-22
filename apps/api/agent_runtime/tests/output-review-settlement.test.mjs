import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import {once} from 'node:events';
import {mkdtemp, rm, writeFile} from 'node:fs/promises';
import {createServer} from 'node:http';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {createInterface} from 'node:readline';
import {fileURLToPath} from 'node:url';
import test from 'node:test';

import {modulePath} from '../../tests/installed-pi-sdk.mjs';

const host = fileURLToPath(new URL('../host.mjs', import.meta.url));
const target = {task_id:'task-a', timeline_version_id:'version-a', timeline_sequence:2,
  artifact_id:'artifact-a', sha256:'a'.repeat(64), producer_job_id:'render-a'};
const jobId = 'observation-a';
const answer = '已抽查当前成片的实际画面。请在作品中查看采样结果和检查范围。';

async function exercise(t, {finishOnSample, status = 'succeeded', wrongVersion = false, extra = false,
  newInput = false} = {}) {
  const cwd = await mkdtemp(join(tmpdir(),'diary-output-settlement-'));
  let count = 0;
  const call = (id, name, args) => ({id,type:'function',function:{name,arguments:JSON.stringify(args)}});
  const submit = call('submit','observe_task_output',{target:{kind:'final'}});
  const read = call('read','read_task_media_job',{job_id:jobId});
  const reads = extra ? [read,call('read-other','read_task_workspace',{})] : [read];
  const server = createServer(async (request, response) => {
    assert.equal(request.url,'/v1/chat/completions');
    for await (const body of request) assert.ok(body.length);
    count++;
    const calls = count === 2 ? [submit] : count === 3 ? reads : null;
    const content = count === 1 ? '待执行检查：observe_task_output' : newInput ? '已收到另外的编辑要求。' : answer;
    const delta = calls ? {role:'assistant',tool_calls:calls.map((tool,index)=>({...tool,index}))} : {role:'assistant',content};
    const chunk = {id:`fixture-${count}`,model:'synthetic',choices:[{index:0,delta,finish_reason:calls?'tool_calls':'stop'}],
      usage:{prompt_tokens:5,completion_tokens:2,total_tokens:7}};
    response.writeHead(200,{'content-type':'text/event-stream'}).end(`data: ${JSON.stringify(chunk)}\n\ndata: [DONE]\n\n`);
  });
  server.listen(0,'127.0.0.1');
  await once(server,'listening');
  t.after(async () => {server.closeAllConnections();server.close();await rm(cwd,{recursive:true,force:true});});
  await writeFile(join(cwd,'models.json'), JSON.stringify({providers:{'ai-video-diary':{
    baseUrl:`http://127.0.0.1:${server.address().port}/v1`, api:'openai-completions', apiKey:'fixture-key',
    models:[{id:'synthetic',contextWindow:16384,maxTokens:1024}],
  }}}));
  const extensionPath = join(cwd,'extension.mjs');
  await writeFile(extensionPath, `const target = ${JSON.stringify(target)};
    export function createDiaryExtension(_env,business) {
      return {rebind:async()=>{},extension:agent=>{
        for (const name of ['observe_task_output','read_task_media_job','read_task_workspace']) {
          agent.registerTool({name,label:name,description:'Isolated receipt fixture',
            parameters:{type:'object',properties:{target:{type:'object',properties:{kind:{type:'string'}}},job_id:{type:'string'}}},
            execute:async(id,args,signal)=>{
              const payload = {target:args.target,request_id:'request-a',expected_timeline_version_id:target.timeline_version_id,
                expected_timeline_sequence:target.timeline_sequence};
              const receipt = await business(name,{task_id:target.task_id,job_id:args.job_id,payload},{callId:id,toolCallId:id,signal});
              const details = receipt.ok ? {kind:'task_media_job',media_job:receipt.value} : {failure:receipt.failure};
              return {content:[{type:'text',text:JSON.stringify(details)}],details,isError:!receipt.ok};
            }});
        }
      }};
    }`);
  const job = {job_id:jobId,status,result_kind:'observation',result:status === 'succeeded' ? {
    observation_id:jobId,task_id:target.task_id,timeline_version_id:wrongVersion ? 'wrong-version' : target.timeline_version_id,
    timeline_sequence:target.timeline_sequence,output_role:'composed_output',target:{kind:'final'},
    measurement_scope:'actual_output_bounded_frames',output:{artifact_id:target.artifact_id,sha256:target.sha256,
      producer_job_id:target.producer_job_id},samples:[{frame_timestamp_seconds:0}],
  } : null};
  const requests = [];
  const events = [];
  const child = spawn(process.execPath,[host],{env:{...process.env,AI_VIDEO_DIARY_AGENT_TURN_ID:'fixture-turn',
    AI_VIDEO_DIARY_AGENT_TASK_ID:target.task_id, AI_VIDEO_DIARY_LLM_ANONYMOUS_LOCAL:''},stdio:['pipe','pipe','pipe']});
  t.after(()=>{if (child.exitCode === null) child.kill();});
  let stderr = '';
  child.stderr.setEncoding('utf8').on('data',data=>{stderr+=data;});
  const send = data => child.stdin.write(JSON.stringify(data)+'\n');
  let offered = false;
  const lines = createInterface({input:child.stdout});
  lines.on('line',line=>{
    const event = JSON.parse(line);
    events.push(event);
    if (event.type === 'diary_business_call') {
      requests.push(event.operation);
      const value = event.operation === 'observe_task_output' ? {...job,status:'queued',result:null} : job;
      send({type:'diary_business_result',call_id:event.call_id,ok:true,value});
    } else if (event.type === 'diary_input_checkpoint') {
      let result = null;
      if (newInput && requests.includes('read_task_media_job')) {
        if (!offered && event.phase === 'next') {
          offered = true;
          result = {input_id:'additional-input',message:'请另行核对新的编辑要求',mode:'steer'};
        } else if (event.phase === 'consume') {
          result = {environment:{AI_VIDEO_DIARY_AGENT_INPUT_ID:'additional-input'},frozen_context:{target_snapshot:{}}};
        }
      }
      send({type:'diary_input_response',checkpoint_id:event.checkpoint_id,result});
    }
  });
  const done = once(child,'close');
  send({modulePath,cwd,sessionDir:join(cwd,'sessions'),sessionId:'11111111-1111-4111-8111-111111111111',
    modelId:'synthetic',modelProvider:'deepseek',tools:['observe_task_output','read_task_media_job','read_task_workspace'],
    systemPrompt:'Isolated fixed output review',message:'只检查当前已交付成片的实际画面',extensionPath,
    businessEnabled:true,inputEnabled:true,continuationPolicy:{kind:'final_output_review',maxTurns:1,output:target,finishOnSample}});
  const [code] = await done;
  assert.equal(code,0,stderr);
  const result = events.find(event=>event.type === 'creation_session_result');
  assert.equal(result.status,'settled');
  assert.equal(result.model_attempts.length,count);
  return {count,requests,result,job};
}

test('the same completed frozen review sends three rather than four actual HTTP requests', {timeout:20000}, async t=>{
  const before = await exercise(t);
  const after = await exercise(t,{finishOnSample:true});
  assert.equal(before.count,4);
  assert.equal(after.count,3);
  assert.deepEqual(after.requests,before.requests);
  assert.deepEqual(after.requests,['observe_task_output','read_task_media_job']);
  const result = run => run.result.tool_results.at(-1).result.details.media_job;
  assert.deepEqual(result(after),result(before));
  assert.deepEqual(result(after),after.job);
  assert.equal(after.result.answer,before.result.answer);
  assert.equal(after.result.tool_results.at(-1).result.terminate,true);
});

test('an incomplete or out-of-scope review and a newly queued input keep the next request', {timeout:25000}, async t=>{
  for (const fixture of [{status:'running'},{status:'failed'},{wrongVersion:true},{extra:true},{newInput:true},
    {finishOnSample:'true'}]) {
    const run = await exercise(t,{finishOnSample:true,...fixture});
    assert.equal(run.count,4,JSON.stringify(fixture));
    if (fixture.extra) assert.deepEqual(run.requests,['observe_task_output','read_task_media_job','read_task_workspace']);
    if (fixture.newInput) {
      assert.equal(run.result.input_id,'additional-input');
      assert.equal(run.result.answer,'已收到另外的编辑要求。');
    } else assert.ok(!run.result.tool_results.some(event=>event.result.terminate));
  }
});
