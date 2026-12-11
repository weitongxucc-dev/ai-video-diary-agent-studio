import test from 'node:test';
import assert from 'node:assert/strict';
import {createServer} from 'node:http';
import {mkdtemp,writeFile,chmod,symlink,rm,readFile,readdir} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {spawn} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {runCli,readConfig} from './yaohe.mjs';
import * as publicCli from './yaohe.mjs';

const REQUEST = '12345678-1234-4321-8123-123456789abc';
const TOKEN = 'FAKE-LOCAL-TOKEN-only-synthetic';
const TASK = 'task_synthetic';
const PREFIX = `/api/creation-tasks/${TASK}`;
const query = phase => `${PREFIX}/assistant/edit-requests/${REQUEST}?phase=${phase}`;
const executionLocator = PREFIX+'/execution';
const executionInput = {script_id:'script_confirmed',input_digest:'e'.repeat(64),requirements_confirmed:true};
const executionStatus = (status,jobId='execution_original',videoReady=false) => ({task_id:TASK,
  job:{id:jobId,task_id:TASK,kind:'creation_task_execution',input_digest:executionInput.input_digest,status},video_ready:videoReady});
const absent = response => send(response,404,{detail:'not found'});
const send = (response,status,data) => { response.writeHead(status,{'Content-Type':'application/json'}); response.end(JSON.stringify(data)); };

test('CLI retains public exports while command groups depend only on shared boundaries',async()=>{
  assert.deepEqual(Object.keys(publicCli).sort(),['outcome','readConfig','runCli']);
  assert.equal(readConfig,(await import('./yaohe/configuration.mjs')).readConfig);
  assert.equal(publicCli.outcome,(await import('./yaohe/receipts.mjs')).outcome);
  for(const name of await readdir(new URL('./yaohe/',import.meta.url))) {
    if(!name.endsWith('.mjs'))continue;
    const source=await readFile(new URL(`./yaohe/${name}`,import.meta.url),'utf8');
    assert.doesNotMatch(source,/from ['"].*yaohe\.mjs['"]|process\.env/);
    if(name!=='transport.mjs')assert.doesNotMatch(source,/\bfetch\(/);
  }
  const entry=await readFile(new URL('./yaohe.mjs',import.meta.url),'utf8');
  assert.doesNotMatch(entry,/function (?:client|receipt|submitExecution|executionResult)\(/);
});

async function fixture(t,handler) {
  const directory = await mkdtemp(join(tmpdir(),'yaohe-cli-'));
  const calls = [];
  const server = createServer(async (request,response) => {
    const chunks=[]; for await (const chunk of request) chunks.push(chunk);
    const text = Buffer.concat(chunks).toString();
    const call={method:request.method,url:request.url,headers:request.headers,body:text ? JSON.parse(text) : null};
    calls.push(call);
    try { await handler(call,response); } catch { send(response,500,{detail:'fixture handler failed'}); }
  });
  await new Promise(resolve => server.listen(0,'127.0.0.1',resolve));
  const config=join(directory,'config.json');
  await writeFile(config,JSON.stringify({api_base:`http://127.0.0.1:${server.address().port}`,local_member_token:TOKEN}),{mode:0o600});
  t.after(async () => { server.closeAllConnections(); await new Promise(resolve=>server.close(resolve)); await rm(directory,{recursive:true,force:true}); });
  return {directory,config,calls,async cli(...args) {
    let output=''; const code=await runCli(['--config',config,...args],{stdout:{write:value=>output+=value}});
    return {code,output,json:JSON.parse(output)};
  }};
}

test('ordinary capability/task/material GET consumers preserve API schemas',async t=>{
  const f=await fixture(t,(call,res)=>{
    if(call.url.endsWith('/assistant/edit-capabilities')) return send(res,200,{operations:[{operation_type:'ReplaceClip',available:true}],schema:{properties:{operation_type:{type:'string'}}},units:{source_start_seconds:'seconds'}});
    return send(res,200,{server:'actual-fixture'});
  });
  assert.equal((await f.cli('capabilities','list')).code,0);
  assert.equal((await f.cli('capabilities','list','--task',TASK)).code,0);
  const described=await f.cli('capabilities','describe','ReplaceClip','--task',TASK);
  assert.equal(described.json.data.schema.properties.operation_type.type,'string');
  await f.cli('task','inspect',TASK);
  await f.cli('material','inspect','asset_synthetic');
  await f.cli('material','search','--query','城市','--role','b_roll','--limit','8');
  assert.ok(f.calls.every(call=>call.method==='GET'&&call.headers['x-local-member-token']===TOKEN));
  assert.equal(f.calls[0].url,'/api/assistant/capabilities');
  assert.equal(new URL(f.calls.at(-1).url,'http://fixture').searchParams.get('usage_role'),'b_roll');
});

test('preview binds current version once and keeps a stable UUID without assistant identity',async t=>{
  const f=await fixture(t,(call,res)=>{
    if(call.url===query('preview')) return absent(res);
    if(call.url===PREFIX) return send(res,200,{task:{current_timeline_version_id:'version_original',timeline_sequence:7}});
    return send(res,200,{proposal:{id:'proposal_synthetic'},preview:{}});
  });
  const action=join(f.directory,'edit.json');
  await writeFile(action,JSON.stringify({operation_type:'ReplaceClip',clip_id:'clip_2',asset_id:'asset_2',segment_id:'segment_1'}));
  const result=await f.cli('edit','preview',TASK,'--file',action,'--request-id',REQUEST);
  assert.equal(result.code,0);
  assert.deepEqual(f.calls.map(call=>[call.method,call.url]),[['GET',query('preview')],['GET',PREFIX],['POST',PREFIX+'/edits/exact/preview']]);
  const body=f.calls.at(-1).body;
  assert.equal(body.request_id,REQUEST);
  assert.equal(body.expected_timeline_version_id,'version_original');
  assert.equal(body.expected_timeline_sequence,7);
  assert.ok(!Object.hasOwn(body,'assistant_turn_id'));
});

const fineActions = [
  {operation_type:'EditAudioTimeline',audio_edit:{action:'update',target_id:'music_clip',values:{gain_db:-9,fade_out_ms:1000,loudness_target_lufs:null}}},
  {operation_type:'AdjustVisualEffects',clip_ids:['clip_2'],effects:{exposure:.5,temperature:-.2}},
];
for (const action of fineActions) {
  test(`${action.operation_type} uses the same versioned preview/apply endpoints with only explicit patch fields`,async t=>{
    const applyId='12345678-1234-4321-8123-123456789abd';
    const applyQuery=`${PREFIX}/assistant/edit-requests/${applyId}?phase=apply`;
    const f=await fixture(t,(call,res)=>{
      if(call.url===query('preview')||call.url===applyQuery) return absent(res);
      if(call.url===PREFIX) return send(res,200,{task:{current_timeline_version_id:'fine_base',timeline_sequence:8}});
      if(call.url.endsWith('/edits/proposal_fine/result')) return send(res,200,{proposal_id:'proposal_fine',
        base_version_id:'fine_base',input_digest:'a'.repeat(64),status:'proposed',result:null});
      if(call.url.endsWith('/edits/exact/preview')) return send(res,200,{proposal:{id:'proposal_fine',operation:action},preview:{}});
      return send(res,200,{operation:{id:'fine_operation'},result_version_id:'fine_saved'});
    });
    const file=join(f.directory,'fine.json');await writeFile(file,JSON.stringify(action));
    assert.equal((await f.cli('edit','preview',TASK,'--file',file,'--request-id',REQUEST)).code,0);
    assert.equal((await f.cli('edit','apply',TASK,'proposal_fine','--request-id',applyId)).code,0);
    const writes=f.calls.filter(call=>call.method==='POST');
    assert.deepEqual(writes[0].body,{...action,expected_timeline_version_id:'fine_base',expected_timeline_sequence:8,request_id:REQUEST});
    assert.deepEqual(writes[1].body,{request_id:applyId,expected_base_version_id:'fine_base',expected_input_digest:'a'.repeat(64)});
    assert.equal(writes.length,2);
    assert.ok(writes.every(call=>!Object.hasOwn(call.body,'assistant_turn_id')));
    assert.ok(!f.calls.some(call=>call.url.includes('/audio/preview')||call.url.includes('/visual/preview')||call.url.includes('/execution/')));
  });

  for (const status of [403,409,422]) {
    test(`${action.operation_type} preserves API rejection ${status} and never retries or changes its explicit base`,async t=>{
      const f=await fixture(t,(call,res)=>call.method==='GET'?absent(res):send(res,status,{detail:'actual fine edit rejection'}));
      const file=join(f.directory,'fine.json');await writeFile(file,JSON.stringify({...action,
        expected_timeline_version_id:'original_fine_base',expected_timeline_sequence:8}));
      const result=await f.cli('edit','preview',TASK,'--file',file,'--request-id',REQUEST);
      assert.equal(result.code,1);assert.equal(result.json.http_status,status);
      assert.equal(f.calls.filter(call=>call.method==='POST').length,1);
      assert.equal(f.calls.at(-1).body.expected_timeline_version_id,'original_fine_base');
      assert.ok(!f.calls.some(call=>call.url===PREFIX));
    });
  }

  test(`${action.operation_type} with an unknown original receipt queries only and never reads a new edit file`,async t=>{
    const f=await fixture(t,(call,res)=>send(res,200,{status:'unknown',result_status_code:null,result:null}));
    const result=await f.cli('edit','preview',TASK,'--file','unread-fine.json','--request-id',REQUEST);
    assert.equal(result.code,4);assert.equal(result.json.submitted,false);
    assert.deepEqual(f.calls.map(call=>[call.method,call.url]),[['GET',query('preview')]]);
  });
}

test('explicit preview base is preserved and API conflict never retries',async t=>{
  const f=await fixture(t,(call,res)=>call.method==='GET' ? absent(res) : send(res,409,{detail:'stale base'}));
  const action=join(f.directory,'edit.json');
  await writeFile(action,JSON.stringify({operation_type:'TrimClip',clip_id:'clip_2',source_start_seconds:1,
    expected_timeline_version_id:'version_old',expected_timeline_sequence:3}));
  const result=await f.cli('edit','preview',TASK,'--file',action,'--request-id',REQUEST);
  assert.equal(result.code,1); assert.equal(result.json.http_status,409);
  assert.equal(f.calls.at(-1).body.expected_timeline_version_id,'version_old');
  assert.equal(f.calls.filter(call=>call.method==='POST').length,1);
  assert.ok(!f.calls.some(call=>call.url===PREFIX));
});

test('unknown identity only queries and recorded missing binding cannot use a new task base',async t=>{
  let state='unknown';
  const f=await fixture(t,(call,res)=>send(res,200,{status:state,result_status_code:state==='recorded'?200:null,
    result:state==='recorded'?{proposal:{id:'proposal_old'}}:null}));
  let result=await f.cli('edit','preview',TASK,'--file','not-read.json','--request-id',REQUEST);
  assert.equal(result.code,4); assert.equal(result.json.submitted,false);
  state='recorded';
  const action=join(f.directory,'edit.json');await writeFile(action,JSON.stringify({operation_type:'SetClipLock',clip_id:'clip_1',locked:true}));
  result=await f.cli('edit','preview',TASK,'--file',action,'--request-id',REQUEST);
  assert.equal(result.code,4); assert.equal(result.json.request_locator,query('preview'));
  assert.ok(f.calls.every(call=>call.method==='GET'));
});

test('same request identity with changed preview parameters is checked by the API',async t=>{
  const f=await fixture(t,(call,res)=>call.method==='GET'?send(res,200,{status:'recorded',result_status_code:200,result:{proposal:{id:'proposal_old'}}}):send(res,409,{detail:'request bound to different input'}));
  const action=join(f.directory,'edit.json');await writeFile(action,JSON.stringify({operation_type:'SetClipLock',clip_id:'clip_1',locked:false,expected_timeline_version_id:'v1',expected_timeline_sequence:1}));
  const result=await f.cli('edit','preview',TASK,'--file',action,'--request-id',REQUEST);
  assert.equal(result.code,1);assert.equal(result.json.http_status,409);
  assert.equal(f.calls.filter(call=>call.method==='POST').length,1);
  assert.equal(f.calls.at(-1).body.locked,false);
});

test('recorded preview reuses only original base and sends current action for API comparison',async t=>{
  const f=await fixture(t,(call,res)=>call.method==='GET'?send(res,200,{status:'recorded',result_status_code:200,
    submitted_input:{operation_type:'SetClipLock',clip_id:'clip_1',locked:true,request_id:REQUEST,
      expected_timeline_version_id:'original_v1',expected_timeline_sequence:1,assistant_turn_id:'must_not_copy'},
    result:{proposal:{id:'proposal_old'}}}):send(res,409,{detail:'different action'}));
  const action=join(f.directory,'edit.json');await writeFile(action,JSON.stringify({operation_type:'SetClipLock',clip_id:'clip_1',locked:false}));
  const result=await f.cli('edit','preview',TASK,'--file',action,'--request-id',REQUEST);
  assert.equal(result.code,1);assert.equal(f.calls.at(-1).body.locked,false);
  assert.equal(f.calls.at(-1).body.expected_timeline_version_id,'original_v1');
  assert.ok(!Object.hasOwn(f.calls.at(-1).body,'assistant_turn_id'));
  assert.ok(!f.calls.some(call=>call.url===PREFIX));
});

test('recorded same request with a different proposal is rejected by common API',async t=>{
  const f=await fixture(t,(call,res)=>call.method==='GET'?send(res,200,{status:'recorded',result_status_code:200,
    submitted_input:{proposal_id:'proposal_old',base_version_id:'original_base',input_digest:'a'.repeat(64),
      request:{request_id:REQUEST,expected_base_version_id:'original_base',expected_input_digest:'a'.repeat(64)}},
    result:{operation:{id:'operation_old'}}}):send(res,409,{detail:'different proposal'}));
  const result=await f.cli('edit','apply',TASK,'proposal_new','--request-id',REQUEST);
  assert.equal(result.code,1);assert.equal(result.json.http_status,409);
  assert.equal(f.calls.at(-1).url,PREFIX+'/edits/proposal_new/confirm');
  assert.equal(f.calls.at(-1).body.expected_base_version_id,'original_base');
  assert.ok(!f.calls.some(call=>call.url===PREFIX));
});

test('unknown POST queries once and returns original locator without a second POST',async t=>{
  const f=await fixture(t,(call,res)=>call.method==='GET' ?
    call.url===PREFIX ? send(res,200,{task:{current_timeline_version_id:'v1',timeline_sequence:1}}) : absent(res)
    : send(res,500,{detail:'result lost'}));
  const action=join(f.directory,'edit.json'); await writeFile(action,JSON.stringify({operation_type:'SetClipLock',clip_id:'clip_1',locked:true}));
  const result=await f.cli('edit','preview',TASK,'--file',action,'--request-id',REQUEST);
  assert.equal(result.code,4); assert.equal(result.json.request_locator,query('preview'));
  assert.equal(f.calls.filter(call=>call.method==='POST').length,1);
  assert.equal(f.calls.filter(call=>call.url===query('preview')).length,2);
});

test('apply reads original proposal base/digest and queued never counts as completion',async t=>{
  const f=await fixture(t,(call,res)=>{
    if(call.url===query('apply')) return absent(res);
    if(call.url.endsWith('/result')) return send(res,200,{proposal_id:'proposal_1',base_version_id:'original_base',input_digest:'a'.repeat(64),status:'proposed',result:null});
    return send(res,200,{status:'queued',job_id:'job_1',request_id:REQUEST});
  });
  const result=await f.cli('edit','apply',TASK,'proposal_1','--request-id',REQUEST);
  assert.equal(result.code,3); assert.equal(result.json.state,'pending');
  assert.deepEqual(f.calls.at(-1).body,{request_id:REQUEST,expected_base_version_id:'original_base',expected_input_digest:'a'.repeat(64)});
  assert.ok(!f.calls.some(call=>call.url===PREFIX));
});

test('request query preserves failed original HTTP result',async t=>{
  const f=await fixture(t,(call,res)=>send(res,200,{status:'recorded',result_status_code:409,result:{detail:'stale'}}));
  const result=await f.cli('request','query',TASK,REQUEST,'--phase','apply');
  assert.equal(result.code,1); assert.equal(result.json.data.result_status_code,409);
  assert.equal(f.calls[0].url,query('apply'));
});

test('job wait is finite and cancellation is a single ordinary POST',async t=>{
  const f=await fixture(t,(call,res)=>send(res,200,{job_id:'job_1',status:call.method==='POST'?'cancelled':'queued',result:null}));
  const {jobCommand}=await import('./yaohe/job-commands.mjs');
  const jobPath=`${PREFIX}/media-jobs/job_1`;
  const originalNow=Date.now;
  let now=0;
  let reads=0;
  try {
    Date.now=()=>now;
    const waiting=await jobCommand(async(path,options)=>{
      assert.equal(++reads,1);
      assert.equal(path,jobPath);
      assert.deepEqual(options,{timeout:30});
      now=30;
      return {job_id:'job_1',status:'queued',result:null};
    },{positional:['job','wait',TASK,'job_1'],flags:{'timeout-seconds':'0.03'}});
    assert.equal(waiting.code,3);
    assert.equal(waiting.state,'pending');
    assert.equal(waiting.job_locator,jobPath);
  } finally {
    Date.now=originalNow;
  }
  const cancelled=await f.cli('job','cancel',TASK,'job_1');
  assert.equal(cancelled.code,0); assert.equal(cancelled.json.data.status,'cancelled');
  assert.deepEqual(f.calls.map(({method,url})=>[method,url]),[['POST',`${jobPath}/cancel`]]);
});

test('job succeeded needs result and failed remains failed',async t=>{
  let state='succeeded',result=null;
  const f=await fixture(t,(call,res)=>send(res,200,{job_id:'job_1',status:state,result}));
  assert.equal((await f.cli('job','inspect',TASK,'job_1')).code,4);
  result={artifact_id:'actual_fixture'};
  assert.equal((await f.cli('job','inspect',TASK,'job_1')).code,0);
  state='failed'; assert.equal((await f.cli('job','inspect',TASK,'job_1')).code,1);
});

test('execution preview stays read-only and explicit start relays the confirmed script/digest without fabricated request fields',async t=>{
  const f=await fixture(t,(call,res)=>{
    if(call.url===executionLocator+'/preview') return send(res,200,{task_id:TASK,script_id:executionInput.script_id,
      input_digest:executionInput.input_digest,requirements:{can_continue:true}});
    if(call.method==='GET') return send(res,200,{task_id:TASK,job:null,video_ready:false});
    return send(res,202,executionStatus('queued'));
  });
  assert.equal((await f.cli('execution','preview',TASK)).code,0);
  assert.equal((await f.cli('execution','status',TASK)).json.state,'not_started');
  const file=join(f.directory,'execution.json');await writeFile(file,JSON.stringify(executionInput));
  const result=await f.cli('execution','start',TASK,'--file',file);
  assert.equal(result.code,3);assert.equal(result.json.state,'pending');assert.equal(result.json.job_id,'execution_original');
  const writes=f.calls.filter(call=>call.method==='POST');
  assert.equal(writes.length,1);
  assert.equal(writes[0].url,`${executionLocator}/start?request_id=${result.json.request_id}`);
  assert.deepEqual(writes[0].body,executionInput);
  assert.ok(!f.calls.some(call=>call.url.includes('/assistant/edit-requests/')));
});

for (const [status,ready,code] of [['succeeded',true,0],['failed',false,1],['cancelled',false,1],['interrupted',false,3],['succeeded',false,4]]) {
  test(`execution status maps ${status}/current video ${ready} to ${code}`,async t=>{
    const f=await fixture(t,(call,res)=>send(res,200,executionStatus(status,'execution_original',ready)));
    const result=await f.cli('execution','status',TASK);
    assert.equal(result.code,code);assert.ok(f.calls.every(call=>call.method==='GET'));
    if(code!==4) assert.equal(result.json.data.job.status,status);
  });
}

test('execution start requires actual fields and an explicit true confirmation instead of copying or defaulting from preview',async t=>{
  const f=await fixture(t,(call,res)=>send(res,200,{}));
  const file=join(f.directory,'execution.json');
  for(const input of [{...executionInput,requirements_confirmed:false},{script_id:executionInput.script_id,requirements_confirmed:true},
    {input_digest:executionInput.input_digest,requirements_confirmed:true}]) {
    await writeFile(file,JSON.stringify(input));
    assert.equal((await f.cli('execution','start',TASK,'--file',file)).code,2);
  }
  assert.equal(f.calls.length,0);
});

test('execution start keeps the supplied digest on API CAS rejection and submits only once',async t=>{
  const f=await fixture(t,(call,res)=>call.method==='GET'?send(res,200,executionStatus('succeeded')):
    send(res,409,{detail:'script or making requirements changed'}));
  const file=join(f.directory,'execution.json');await writeFile(file,JSON.stringify(executionInput));
  const result=await f.cli('execution','start',TASK,'--file',file);
  assert.equal(result.code,1);assert.equal(result.json.http_status,409);assert.equal(result.json.execution_locator,executionLocator);
  assert.deepEqual(f.calls.at(-1).body,executionInput);
  assert.deepEqual(f.calls.map(call=>call.method),['GET','POST']);
});

const sourceExecutionInput = {...executionInput,script_id:null};
const sourceExecutionStatus = {
  ...executionStatus('queued'),
  task_execution:{task_kind:'source_video_edit'},
  duration_consistency:{timeline_version_id:'source_draft'},
};

test('source execution begins once with explicit null and recovers the same version and UUID after a lost response',async t=>{
  const path=`${executionLocator}/requests/${REQUEST}`;
  const f=await fixture(t,(call,res)=>{
    if(call.url===executionLocator) return send(res,200,sourceExecutionStatus);
    if(call.method==='POST') { res.destroy(); return; }
    assert.equal(call.url,path);
    return send(res,200,{...sourceExecutionStatus,request_id:REQUEST,action:'start',
      inputs:{script_id:null,input_digest:executionInput.input_digest,timeline_version_id:'source_draft'},
      input_digest:executionInput.input_digest,device_queue_active:true});
  });
  const file=join(f.directory,'source-execution.json');
  await writeFile(file,JSON.stringify(sourceExecutionInput));

  const started=await f.cli('execution','start',TASK,'--file',file,'--request-id',REQUEST);
  assert.equal(started.code,3);
  assert.equal(started.json.request_id,REQUEST);
  assert.equal(started.json.recovered,true);
  assert.equal(started.json.job_id,'execution_original');

  const recovered=await f.cli('execution','request',TASK,REQUEST);
  assert.equal(recovered.code,3);
  assert.equal(recovered.json.job_id,started.json.job_id);
  assert.equal(recovered.json.submitted,false);
  assert.deepEqual(f.calls.map(call=>[call.method,call.url]),[
    ['GET',executionLocator],
    ['POST',`${executionLocator}/start?request_id=${REQUEST}&expected_timeline_version_id=source_draft`],
    ['GET',path],['GET',path],
  ]);
  assert.deepEqual(f.calls[1].body,sourceExecutionInput);
  assert.ok(f.calls.every(call=>call.headers['x-local-member-token']===TOKEN));
});

test('explicit null cannot submit a scripted task or a source task without its version fact',async t=>{
  let status={...sourceExecutionStatus,task_execution:{task_kind:'scripted_creation'}};
  const f=await fixture(t,(_call,res)=>send(res,200,status));
  const file=join(f.directory,'null-execution.json');
  await writeFile(file,JSON.stringify(sourceExecutionInput));

  const scripted=await f.cli('execution','start',TASK,'--file',file,'--request-id',REQUEST);
  assert.equal(scripted.code,2);
  assert.match(scripted.json.error,/原片制作/);

  status={...sourceExecutionStatus,duration_consistency:{}};
  const noVersion=await f.cli('execution','start',TASK,'--file',file,'--request-id',REQUEST);
  assert.equal(noVersion.code,4);
  assert.match(noVersion.json.error,/缺少可核验的制作基准版本/);
  assert.deepEqual(f.calls.map(call=>[call.method,call.url]),[
    ['GET',executionLocator],['GET',executionLocator],
  ]);
});

for(const [httpStatus,detail] of [[403,'成员无权提交'],[409,'文案或制作要求已变化，请重新检查并确认']]) {
  test(`source execution reports server rejection ${httpStatus} without resubmitting`,async t=>{
    const f=await fixture(t,(call,res)=>call.method==='GET' ? send(res,200,sourceExecutionStatus)
      : send(res,httpStatus,{detail}));
    const file=join(f.directory,'source-execution.json');
    await writeFile(file,JSON.stringify({...sourceExecutionInput,input_digest:'d'.repeat(64)}));

    const failed=await f.cli('execution','start',TASK,'--file',file,'--request-id',REQUEST);
    assert.equal(failed.code,1);
    assert.equal(failed.json.http_status,httpStatus);
    assert.equal(failed.json.data.detail,detail);
    assert.equal(failed.json.request_id,REQUEST);
    assert.deepEqual(f.calls.map(call=>call.method),['GET','POST']);
    assert.equal(f.calls[1].body.script_id,null);
    assert.equal(f.calls[1].body.input_digest,'d'.repeat(64));
  });
}

test('execution start reports a reused valid existing job without claiming a new job',async t=>{
  const f=await fixture(t,(call,res)=>send(res,call.method==='POST'?202:200,executionStatus('succeeded','execution_original',true)));
  const file=join(f.directory,'execution.json');await writeFile(file,JSON.stringify(executionInput));
  const result=await f.cli('execution','start',TASK,'--file',file);
  assert.equal(result.code,0);assert.equal(result.json.previous_job_id,'execution_original');assert.equal(result.json.reused_job,true);
  assert.equal(f.calls.filter(call=>call.method==='POST').length,1);
});

for (const action of ['start','resume']) {
  test(`lost execution ${action} recovers only its original receipt without repeating POST`,async t=>{
    const requestId='12345678-1234-4234-9234-123456789abc';
    const path=`${executionLocator}/requests/${requestId}`;
    const inputs=action==='start'
      ? {script_id:executionInput.script_id,input_digest:executionInput.input_digest}
      : {job_id:'execution_original',input_digest:executionInput.input_digest};
    let accepted=false;
    const f=await fixture(t,(call,res)=>{
      if(call.method==='POST') {
        const submitted=new URL(call.url,'http://localhost');
        assert.equal(submitted.pathname,`${executionLocator}/${action}`);
        assert.equal(submitted.searchParams.get('request_id'),requestId);
        if (action==='resume') assert.equal(submitted.searchParams.get('expected_job_id'),inputs.job_id);
        accepted=true;
        res.destroy();
        return;
      }
      if(call.url===path && accepted) return send(res,200,{...executionStatus('queued'),
        request_id:requestId,action,inputs,input_digest:inputs.input_digest,device_queue_active:true});
      return send(res,200,executionStatus('failed'));
    });
    const file=join(f.directory,'execution.json');await writeFile(file,JSON.stringify(executionInput));
    const result=await f.cli('execution',action,TASK,'--request-id',requestId,...(action==='start'?['--file',file]:[]));
    assert.equal(result.code,3);
    assert.equal(result.json.recovered,true);
    assert.equal(result.json.job_id,'execution_original');
    assert.deepEqual(f.calls.map(call=>call.method),['GET','POST','GET']);
    assert.equal(f.calls.at(-1).url,path);
  });
}

test('an accepted execution with a known pre-queue rejection reports the original failed job',async t=>{
  const requestId='22345678-1234-4234-9234-123456789abc';
  const data=executionStatus('failed');
  const f=await fixture(t,(call,res)=>{
    assert.equal(call.method,'GET');
    assert.equal(call.url,`${executionLocator}/requests/${requestId}`);
    return send(res,200,{...data,job:{...data.job,failure_reason:'device admission rejected'},
      request_id:requestId,action:'start',inputs:{script_id:executionInput.script_id,input_digest:data.job.input_digest},
      input_digest:data.job.input_digest,device_queue_active:false});
  });
  const result=await f.cli('execution','request',TASK,requestId);
  assert.equal(result.code,1);
  assert.equal(result.json.accepted,true);
  assert.equal(result.json.submitted,false);
  assert.equal(result.json.device_queue_active,false);
  assert.equal(result.json.data.job.failure_reason,'device admission rejected');
});

test('unknown execution resume never uses a same-input job without its original receipt',async t=>{
  const f=await fixture(t,(call,res)=>{
    if(call.method==='POST') {res.destroy();return;}
    if(call.url.includes('/requests/')) return send(res,404,{detail:'no receipt'});
    return send(res,200,executionStatus('succeeded','execution_original',true));
  });
  const result=await f.cli('execution','resume',TASK);
  assert.equal(result.code,4);
  assert.equal(result.json.job_id,'execution_original');
  assert.equal(f.calls.at(-1).url,`${executionLocator}/requests/${result.json.request_id}`);
  assert.deepEqual(f.calls.map(call=>call.method),['GET','POST','GET']);
});

test('execution resume returning a different job is unknown even when its digest matches',async t=>{
  const f=await fixture(t,(call,res)=>send(res,call.method==='POST'?202:200,
    executionStatus(call.method==='POST'?'queued':'failed',call.method==='POST'?'execution_retry':'execution_original')));
  const result=await f.cli('execution','resume',TASK);
  assert.equal(result.code,4);assert.equal(result.json.job_id,'execution_original');assert.equal(result.json.state,'unknown');
  assert.equal(f.calls.find(call=>call.method==='POST').body,null);
  assert.deepEqual(f.calls.map(call=>call.method),['GET','POST','GET']);
});

test('explicit execution start can return a new job with the supplied digest after an existing job',async t=>{
  const f=await fixture(t,(call,res)=>send(res,call.method==='POST'?202:200,
    executionStatus(call.method==='POST'?'queued':'failed',call.method==='POST'?'execution_new':'execution_original')));
  const file=join(f.directory,'execution.json');await writeFile(file,JSON.stringify(executionInput));
  const result=await f.cli('execution','start',TASK,'--file',file);
  assert.equal(result.code,3);assert.equal(result.json.job_id,'execution_new');assert.equal(result.json.previous_job_id,'execution_original');
  assert.equal(result.json.reused_job,false);assert.deepEqual(f.calls.at(-1).body,executionInput);
  assert.deepEqual(f.calls.map(call=>call.method),['GET','POST']);
});

test('execution wait is finite and a valid original completed result is the only success',async t=>{
  const {executionCommand}=await import('./yaohe/execution-commands.mjs');
  const originalNow=Date.now;
  let now=0;
  const reads=[];
  try {
    Date.now=()=>now;
    const pending=await executionCommand(async(path,options)=>{
      reads.push({path,options});
      now=30;
      return executionStatus('queued');
    },{positional:['execution','wait',TASK,'execution_original'],flags:{'timeout-seconds':'0.03'}});
    const detail=JSON.stringify(pending);
    assert.equal(pending.code,3,detail);
    assert.equal(pending.state,'pending',detail);
    assert.equal(pending.job_id,'execution_original',detail);
    assert.equal(pending.data.task_id,TASK,detail);
    assert.equal(pending.execution_locator,executionLocator,detail);
    assert.equal(now,30);
    assert.deepEqual(reads,[{path:executionLocator,options:{timeout:30}}],JSON.stringify(reads));
  } finally {
    Date.now=originalNow;
  }
  const f=await fixture(t,(call,res)=>send(res,200,executionStatus('succeeded','execution_original',true)));
  const completed=await f.cli('execution','wait',TASK,'execution_original','--timeout-seconds','2');
  assert.equal(completed.code,0,completed.output);
  assert.equal(completed.json.job_id,'execution_original',completed.output);
  assert.equal(completed.json.execution_locator,executionLocator,completed.output);
  assert.equal(f.calls.length,1,JSON.stringify(f.calls));
  assert.ok(f.calls.every(call=>call.method==='GET'&&call.url===executionLocator),JSON.stringify(f.calls));
});

test('execution wait cannot drift to a newer succeeded job after observing the original pending job',async t=>{
  let reads=0;
  const f=await fixture(t,(call,res)=>send(res,200,++reads===1?executionStatus('queued'):
    executionStatus('succeeded','execution_newer',true)));
  const result=await f.cli('execution','wait',TASK,'execution_original','--timeout-seconds','2');
  assert.equal(result.code,4);assert.equal(result.json.job_id,'execution_original');assert.equal(result.json.observed_job_id,'execution_newer');
  assert.equal(f.calls.length,2);assert.ok(f.calls.every(call=>call.method==='GET'));
});

test('timeline binds the version and exposes the recovery locator for each undo or redo',async t=>{
  const f=await fixture(t,(call,res)=>send(res,200,call.method==='GET'?
    {task:{current_timeline_version_id:'v3',timeline_sequence:3}}:{operation:{id:'op_undo'}}));
  const undo=await f.cli('timeline','undo',TASK);
  assert.equal(undo.code,0);
  const requestId=f.calls.at(-1).body.request_id;
  assert.match(requestId,/^[0-9a-f-]{36}$/);
  assert.equal(undo.json.request_locator,PREFIX+'/timeline/restore-requests/'+requestId);
  assert.deepEqual(f.calls.at(-1).body,{request_id:requestId,expected_timeline_version_id:'v3',expected_timeline_sequence:3});
  await f.cli('timeline','redo',TASK,'--expected-version','v2','--expected-sequence','2');
  assert.equal(f.calls.at(-1).url,PREFIX+'/timeline/redo');
  assert.notEqual(f.calls.at(-1).body.request_id,requestId);
  assert.equal(f.calls.filter(call=>call.method==='GET').length,1);
});

test('401 and echoed credentials produce a redacted failure',async t=>{
  const f=await fixture(t,(call,res)=>send(res,401,{detail:`invalid ${TOKEN}`}));
  const result=await f.cli('task','inspect',TASK);
  assert.equal(result.code,1); assert.equal(result.json.http_status,401);
  assert.ok(!result.output.includes(TOKEN));
});

test('cross-origin redirect never sends any credential to the destination',async t=>{
  let leaked=false;
  const target=createServer((req,res)=>{leaked=true;send(res,200,{})});
  await new Promise(resolve=>target.listen(0,'127.0.0.1',resolve));
  t.after(async()=>{target.closeAllConnections();await new Promise(resolve=>target.close(resolve));});
  const f=await fixture(t,(call,res)=>{res.writeHead(307,{Location:`http://127.0.0.1:${target.address().port}/sink`});res.end();});
  const result=await f.cli('task','inspect',TASK);
  assert.equal(result.code,4); assert.equal(leaked,false);
});

test('config rejects permissions, symlink, wrong owner and invalid secret JSON without echo',async t=>{
  const f=await fixture(t,(call,res)=>send(res,200,{}));
  await chmod(f.config,0o644);
  assert.equal((await f.cli('task','inspect',TASK)).code,2);
  await chmod(f.config,0o600);
  const link=join(f.directory,'alias'); await symlink(f.config,link);
  await assert.rejects(readConfig(link));
  const getuid=process.getuid;
  try { process.getuid=()=>getuid()+1; await assert.rejects(readConfig(f.config),/0600/); }
  finally { process.getuid=getuid; }
  await writeFile(f.config,`{"local_member_token":"${TOKEN}", invalid`);
  const invalid=await f.cli('task','inspect',TASK);
  assert.equal(invalid.code,2); assert.ok(!invalid.output.includes(TOKEN));
  assert.equal(f.calls.length,0);
});

test('lost POST response can recover an actual receipt with one GET and no rePOST',async t=>{
  let posted=false;
  const f=await fixture(t,(call,res)=>{
    if(call.method==='POST') {posted=true;res.destroy();return;}
    if(call.url===query('preview')) return posted ? send(res,200,{status:'recorded',result_status_code:200,result:{proposal:{id:'proposal_recovered'}}}) : absent(res);
    return send(res,200,{task:{current_timeline_version_id:'v1',timeline_sequence:1}});
  });
  const action=join(f.directory,'edit.json'); await writeFile(action,JSON.stringify({operation_type:'SetClipLock',clip_id:'clip_1',locked:true}));
  const result=await f.cli('edit','preview',TASK,'--file',action,'--request-id',REQUEST);
  assert.equal(result.code,0); assert.equal(result.json.recovered,true);
  assert.equal(f.calls.filter(call=>call.method==='POST').length,1);
});

test('CLI rejects identity injection and credential arguments before mutation',async t=>{
  const f=await fixture(t,(call,res)=>absent(res));
  const action=join(f.directory,'edit.json'); await writeFile(action,JSON.stringify({operation_type:'SetClipLock',assistant_turn_id:REQUEST}));
  assert.equal((await f.cli('edit','preview',TASK,'--file',action,'--request-id',REQUEST)).code,2);
  assert.equal((await f.cli('task','inspect',TASK,'--local-member-token',TOKEN)).code,2);
  assert.equal(f.calls.filter(call=>call.method==='POST').length,0);
});

test('action file is bounded and regular before any mutation',async t=>{
  const f=await fixture(t,(call,res)=>absent(res));
  const action=join(f.directory,'large.json'); await writeFile(action,' '.repeat(65537));
  assert.equal((await f.cli('edit','preview',TASK,'--file',action,'--request-id',REQUEST)).code,2);
  assert.equal((await f.cli('edit','preview',TASK,'--file','/dev/zero','--request-id',REQUEST)).code,2);
  assert.ok(f.calls.every(call=>call.method==='GET'));
});

test('actual Node entry process emits JSON and a pending exit code',async t=>{
  const f=await fixture(t,(call,res)=>send(res,200,{job_id:'job_1',status:'queued',result:null}));
  const child=spawn(process.execPath,[fileURLToPath(new URL('./yaohe.mjs',import.meta.url)),
    '--config',f.config,'job','inspect',TASK,'job_1'],{stdio:['ignore','pipe','pipe']});
  let output='',errors='';
  child.stdout.on('data',chunk=>output+=chunk);child.stderr.on('data',chunk=>errors+=chunk);
  const code=await new Promise((resolve,reject)=>{child.on('error',reject);child.on('exit',resolve);});
  assert.equal(code,3);assert.equal(JSON.parse(output).data.status,'queued');
  assert.equal(errors,'');assert.ok(!output.includes(TOKEN));
});

test('unavailable query and job reads retain exact recovery locators',async t=>{
  const f=await fixture(t,(call,res)=>send(res,503,{detail:'temporarily unavailable'}));
  const request=await f.cli('request','query',TASK,REQUEST,'--phase','apply');
  assert.equal(request.code,4);assert.equal(request.json.request_locator,query('apply'));
  const job=await f.cli('job','inspect',TASK,'job_1');
  assert.equal(job.code,4);assert.equal(job.json.job_locator,PREFIX+'/media-jobs/job_1');
  assert.ok(f.calls.every(call=>call.method==='GET'));
});

test('existing authorization and cookie are file-only and redacted even in API echoes',async t=>{
  const auth='FAKE-BEARER-from-file',cookie='FAKE-COOKIE-from-file';
  const f=await fixture(t,(call,res)=>send(res,200,{authorization:call.headers.authorization,
    cookie:call.headers.cookie,bare:auth}));
  const base=JSON.parse(await (await import('node:fs/promises')).readFile(f.config,'utf8')).api_base;
  await writeFile(f.config,JSON.stringify({api_base:base,authorization:'Bearer '+auth,cookie:'session='+cookie}));
  const result=await f.cli('task','inspect',TASK);
  assert.equal(result.code,0);
  assert.equal(f.calls[0].headers.authorization,'Bearer '+auth);
  assert.equal(f.calls[0].headers.cookie,'session='+cookie);
  assert.equal(f.calls[0].headers['x-local-member-token'],undefined);
  assert.ok(!result.output.includes(auth)&&!result.output.includes(cookie));
});

test('first apply of an already completed proposal still binds stable identity through confirm',async t=>{
  let bound=false;
  const operation={id:'operation_original'};
  const f=await fixture(t,(call,res)=>{
    if(call.url===query('apply')) return bound ? send(res,200,{status:'recorded',result_status_code:200,result:{operation}}) : absent(res);
    if(call.url.endsWith('/result')) return send(res,200,{proposal_id:'proposal_1',base_version_id:'original_base',
      input_digest:'a'.repeat(64),status:'confirmed',result:{operation}});
    assert.equal(call.url,PREFIX+'/edits/proposal_1/confirm');
    assert.equal(call.body.request_id,REQUEST);bound=true;
    return send(res,200,{operation});
  });
  const applied=await f.cli('edit','apply',TASK,'proposal_1','--request-id',REQUEST);
  assert.equal(applied.code,0);assert.equal(applied.json.submitted,true);
  assert.equal(applied.json.data.operation.id,'operation_original');
  assert.equal(f.calls.filter(call=>call.method==='POST').length,1);
  const located=await f.cli('request','query',TASK,REQUEST,'--phase','apply');
  assert.equal(located.code,0);assert.equal(located.json.data.result.operation.id,'operation_original');
});

test('scoped receipt 404 with completed proposal cannot bypass a cross-scope stable-ID conflict',async t=>{
  const f=await fixture(t,(call,res)=>{
    if(call.url===query('apply')) return absent(res);
    if(call.url.endsWith('/result')) return send(res,200,{proposal_id:'proposal_1',base_version_id:'original_base',
      input_digest:'a'.repeat(64),status:'confirmed',result:{operation:{id:'operation_original'}}});
    return send(res,409,{detail:'request identity already belongs to another task'});
  });
  const result=await f.cli('edit','apply',TASK,'proposal_1','--request-id',REQUEST);
  assert.equal(result.code,1);assert.equal(result.json.http_status,409);
  assert.equal(result.json.request_locator,query('apply'));
  assert.equal(f.calls.filter(call=>call.method==='POST').length,1);
});

test('proposal without result and with unknown state remains query-only',async t=>{
  const f=await fixture(t,(call,res)=>call.url===query('apply') ? absent(res) :
    send(res,200,{proposal_id:'proposal_1',base_version_id:'original_base',input_digest:'a'.repeat(64),status:'confirmed',result:null}));
  const result=await f.cli('edit','apply',TASK,'proposal_1','--request-id',REQUEST);
  assert.equal(result.code,4);assert.equal(result.json.submitted,false);
  assert.ok(f.calls.every(call=>call.method==='GET'));
});

const PROGRAM = {script_source:"from PIL import Image\nImage.new('RGBA',(64,64),'blue').save(outputs['panel.png'])",
  language:'python',purpose:'preview',parameters:{color:'blue'},input_refs:[],
  requested_outputs:[{name:'panel.png',max_bytes:65536,width:64,height:64}]};
const scriptQuery = `${PREFIX}/assistant/edit-requests/${REQUEST}?phase=script`;
const scriptJob = {job_id:'job_png',status:'queued',result_kind:'graphic_source',result:null,base_version_id:'version_original'};

test('script capabilities and successful sources are actual authenticated GET routes',async t=>{
  const f=await fixture(t,(call,res)=>send(res,200,call.url.endsWith('/graphics/sources') ? [] :
    {task_id:TASK,available:false,reason:'missing dedicated budget',schema:{type:'object',properties:{script_source:{type:'string'}}}}));
  const result=await f.cli('script','capabilities',TASK);
  assert.equal(result.json.data.available,false);
  await f.cli('script','sources',TASK);
  assert.deepEqual(f.calls.map(call=>call.url),[PREFIX+'/assistant/media-script-capabilities',PREFIX+'/graphics/sources']);
  assert.ok(f.calls.every(call=>call.method==='GET'&&call.headers['x-local-member-token']===TOKEN));
});

test('script submit binds one current version, stable UUID and phase without fabricating assistant identity',async t=>{
  const f=await fixture(t,(call,res)=>call.url===scriptQuery ? absent(res) : call.url===PREFIX ?
    send(res,200,{task:{current_timeline_version_id:'version_original',timeline_sequence:7}}) : send(res,202,scriptJob));
  const file=join(f.directory,'script.json');await writeFile(file,JSON.stringify(PROGRAM));
  const result=await f.cli('script','submit',TASK,'--file',file,'--request-id',REQUEST);
  assert.equal(result.code,3);
  assert.deepEqual(f.calls.map(call=>[call.method,call.url]),[['GET',scriptQuery],['GET',PREFIX],['POST',PREFIX+'/media-scripts/preview']]);
  const body=f.calls.at(-1).body;
  assert.equal(body.script_source,PROGRAM.script_source);
  assert.equal(body.request_id,REQUEST);assert.equal(body.expected_timeline_sequence,7);
  assert.ok(!Object.hasOwn(body,'assistant_turn_id'));
});

test('recorded script never masks a changed program or replaces its original version',async t=>{
  const original={...PROGRAM,script_source:'original source',request_id:REQUEST,expected_timeline_version_id:'original-base',expected_timeline_sequence:3};
  const f=await fixture(t,(call,res)=>call.url===scriptQuery ? send(res,200,{status:'recorded',submitted_input:original,result:scriptJob}) :
    send(res,409,{detail:'same UUID with different program rejected'}));
  const file=join(f.directory,'different-script.json');await writeFile(file,JSON.stringify(PROGRAM));
  const result=await f.cli('script','submit',TASK,'--file',file,'--request-id',REQUEST);
  assert.equal(result.code,1);
  assert.equal(f.calls.at(-1).body.script_source,PROGRAM.script_source);
  assert.equal(f.calls.at(-1).body.expected_timeline_version_id,'original-base');
  assert.ok(!f.calls.some(call=>call.url===PREFIX));
  assert.equal(f.calls.filter(call=>call.method==='POST').length,1);
});

test('unknown script receipt does not POST or change its request phase',async t=>{
  const f=await fixture(t,(_call,res)=>send(res,200,{status:'unknown',result:null}));
  const file=join(f.directory,'script.json');await writeFile(file,JSON.stringify(PROGRAM));
  const result=await f.cli('script','submit',TASK,'--file',file,'--request-id',REQUEST);
  assert.equal(result.code,4);assert.equal(f.calls.length,1);assert.equal(f.calls[0].url,scriptQuery);
  const queried=await f.cli('request','query',TASK,REQUEST,'--phase','script');
  assert.equal(queried.code,4);assert.ok(f.calls.every(call=>call.method==='GET'));
});

const TOOL='script_tool_actual';
const toolRecipe={tool_id:TOOL,version:1,active:true,name:'Panel',description:'Draw a panel',parameter_schema:{type:'object',properties:{color:{type:'string'}}}};
const toolQuery=`/api/media-script-tools/requests/${REQUEST}`;

test('tool discovery and metadata save use ordinary authenticated routes and compare changed inputs',async t=>{
  const f=await fixture(t,(call,res)=>{
    if(call.url===toolQuery)return send(res,200,toolRecipe);
    if(call.method==='POST')return send(res,409,{detail:'same create UUID with different metadata'});
    return send(res,200,call.url==='/api/media-script-tools'?{items:[toolRecipe],truncated:false}:toolRecipe);
  });
  await f.cli('tool','list');await f.cli('tool','describe',TOOL,'--version','1');
  const file=join(f.directory,'tool.json');await writeFile(file,JSON.stringify({producer_job_id:'producer_actual',name:'Changed name',description:'different',parameter_schema:toolRecipe.parameter_schema}));
  const saved=await f.cli('tool','save',TASK,'--file',file,'--request-id',REQUEST);
  assert.equal(saved.code,1);assert.equal(f.calls.at(-1).body.name,'Changed name');
  assert.equal(f.calls.at(-1).body.request_id,REQUEST);assert.ok(!Object.hasOwn(f.calls.at(-1).body,'assistant_turn_id'));
  assert.equal(f.calls.at(-1).url,PREFIX+'/media-script-tools');
});

test('lost creation response reads original UUID once without claiming old metadata fulfilled current request',async t=>{
  let queried=0;
  const f=await fixture(t,(call,res)=>{
    if(call.url===toolQuery)return ++queried===1?absent(res):send(res,200,toolRecipe);
    return res.destroy();
  });
  const file=join(f.directory,'tool.json');await writeFile(file,JSON.stringify({producer_job_id:'producer_actual',name:'Panel',description:'draw',parameter_schema:toolRecipe.parameter_schema}));
  const saved=await f.cli('tool','save',TASK,'--file',file,'--request-id',REQUEST);
  assert.equal(saved.code,4);assert.equal(f.calls.filter(call=>call.method==='POST').length,1);
  assert.equal(queried,2);assert.equal(saved.json.request_locator,toolQuery);
});

test('tool invocation uses explicit tool version with new task/version/inputs and normal script locator',async t=>{
  const f=await fixture(t,(call,res)=>call.url===scriptQuery?absent(res):call.url===PREFIX?
    send(res,200,{task:{current_timeline_version_id:'new-base',timeline_sequence:9}}):send(res,202,scriptJob));
  const file=join(f.directory,'invoke.json');await writeFile(file,JSON.stringify({tool_version:1,parameters:{color:'red'},input_refs:[]}));
  const result=await f.cli('tool','preview',TASK,TOOL,'--file',file,'--request-id',REQUEST);
  assert.equal(result.code,3);assert.equal(f.calls.at(-1).url,PREFIX+`/media-script-tools/${TOOL}/preview`);
  assert.equal(f.calls.at(-1).body.expected_timeline_version_id,'new-base');
  assert.deepEqual(f.calls.at(-1).body.parameters,{color:'red'});
  assert.ok(!Object.hasOwn(f.calls.at(-1).body,'script_source'));
});

test('update and revoke lost replies are not automatically repeated',async t=>{
  const f=await fixture(t,(_call,res)=>res.destroy());
  const file=join(f.directory,'update.json');await writeFile(file,JSON.stringify({expected_version:1,producer_job_id:'producer_new',name:'new',description:'new',parameter_schema:toolRecipe.parameter_schema}));
  assert.equal((await f.cli('tool','update',TOOL,'--file',file)).code,4);
  assert.equal((await f.cli('tool','revoke',TOOL,'--expected-tool-version','1')).code,4);
  assert.deepEqual(f.calls.map(call=>call.method),['PATCH','POST']);
});

test('conversation turn preserves fixed draft/reference and task bindings without an implicit draft write',async t=>{
  const c='4d2caf71-fda5-4ab7-a382-541a1b7ef688';
  const f=await fixture(t,(call,res)=>send(res,200,{turn_id:'turn_original',turn_status:'completed',reply:'已修改'}));
  const file=join(f.directory,'turn.json');
  const payload={message:'只修改第二条字幕',expected_draft_version:9,expected_reference_version:3,context_stage:'montage',expected_timeline_version_id:'version_original',expected_timeline_sequence:7};
  await writeFile(file,JSON.stringify(payload));
  const result=await f.cli('conversation','turn',c,'--task',TASK,'--request-id',REQUEST,'--file',file);
  assert.equal(result.code,0);
  assert.equal(f.calls.length,1);
  assert.equal(f.calls[0].url,PREFIX+'/assistant/turn');
  assert.deepEqual(f.calls[0].body,{...payload,conversation_id:c,client_request_id:REQUEST});
  assert.equal(result.json.request_locator,`/api/assistant/conversations/${c}/requests/${REQUEST}`);
});

test('conversation lost response queries the original UUID once and stays unknown when no receipt exists',async t=>{
  const c='4d2caf71-fda5-4ab7-a382-541a1b7ef688';
  const locator=`/api/assistant/conversations/${c}/requests/${REQUEST}`;
  const f=await fixture(t,(call,res)=>call.method==='POST' ? res.destroy() : absent(res));
  const file=join(f.directory,'turn.json');
  await writeFile(file,JSON.stringify({message:'制作一条介绍片',expected_draft_version:1,expected_reference_version:0}));
  const result=await f.cli('conversation','turn',c,'--request-id',REQUEST,'--file',file);
  assert.equal(result.code,4); assert.equal(f.calls.length,2);
  assert.equal(result.json.client_request_id,REQUEST);
  assert.equal(result.json.request_locator,locator);
  assert.equal(result.json.query_state,'not_recorded');
  assert.deepEqual(f.calls.map(call=>[call.method,call.url]),[['POST','/api/assistant/plan/turn'],['GET',locator]]);
});

test('conversation lost response recovers the original completed turn without a second POST',async t=>{
  const c='4d2caf71-fda5-4ab7-a382-541a1b7ef688';
  const locator=`/api/assistant/conversations/${c}/requests/${REQUEST}`;
  const receipt={client_request_id:REQUEST,conversation_id:c,user_message:'制作一条介绍片',
    request_context:{kind:'home'},expected_draft_version:1,expected_reference_version:0,
    outcome:'consumed',turn_id:'turn_original',turn_status:'completed'};
  const f=await fixture(t,(call,res)=>call.method==='POST' ? res.destroy() : send(res,200,receipt));
  const file=join(f.directory,'turn.json');
  await writeFile(file,JSON.stringify({message:receipt.user_message,expected_draft_version:1,expected_reference_version:0}));
  const result=await f.cli('conversation','turn',c,'--request-id',REQUEST,'--file',file);
  assert.equal(result.code,0,result.output);
  assert.equal(result.json.recovered,true);
  assert.equal(result.json.data.turn_id,'turn_original');
  assert.deepEqual(f.calls.map(call=>[call.method,call.url]),[['POST','/api/assistant/plan/turn'],['GET',locator]]);
});

test('conversation request maps only the original receipt status to done, pending or unknown',async t=>{
  const c='4d2caf71-fda5-4ab7-a382-541a1b7ef688';
  let turnStatus='completed';
  const locator=`/api/assistant/conversations/${c}/requests/${REQUEST}`;
  const f=await fixture(t,(_call,res)=>send(res,200,{client_request_id:REQUEST,conversation_id:c,
    user_message:'原请求',request_context:{kind:'home'},expected_draft_version:1,
    expected_reference_version:0,outcome:'consumed',turn_id:'turn_original',turn_status:turnStatus}));
  const done=await f.cli('conversation','request',c,REQUEST);
  assert.equal(done.code,0); assert.equal(done.json.data.turn_status,'completed');
  turnStatus='running';
  const pending=await f.cli('conversation','request',c,REQUEST);
  assert.equal(pending.code,3); assert.equal(pending.json.state,'pending');
  turnStatus=null;
  const unknown=await f.cli('conversation','request',c,REQUEST);
  assert.equal(unknown.code,4); assert.equal(unknown.json.state,'unknown');
  assert.ok(f.calls.every(call=>call.method==='GET'&&call.url===locator));
});

test('conversation draft conflict and forged identity are not repaired by overwriting',async t=>{
  const c='4d2caf71-fda5-4ab7-a382-541a1b7ef688';
  const f=await fixture(t,(_call,res)=>send(res,409,{detail:'assistant_draft_conflict'}));
  const file=join(f.directory,'draft.json');
  await writeFile(file,JSON.stringify({draft_text:'最终稿',expected_draft_version:2}));
  assert.equal((await f.cli('conversation','draft',c,'--file',file)).code,1);
  assert.equal(f.calls.length,1);
  await writeFile(file,JSON.stringify({message:'生成',expected_draft_version:3,expected_reference_version:0,member_id:'other'}));
  assert.equal((await f.cli('conversation','turn',c,'--file',file,'--request-id',REQUEST)).code,2);
  assert.equal(f.calls.length,1);
});

test('output download binds the authenticated task workspace and current timeline before writing MP4',async t=>{
  const bytes=Buffer.from('fixture-mp4-bytes');
  const f=await fixture(t,(call,res)=>{
    if(call.url===PREFIX) return send(res,200,{task:{workspace_id:'workspace_from_api',
      current_timeline_version_id:'version_ready',timeline_sequence:12,output_ready:true}});
    assert.equal(call.url,PREFIX+'/output?expected_version_id=version_ready');
    res.writeHead(200,{'Content-Type':'video/mp4','Content-Length':String(bytes.length),
      'X-Timeline-Version-Id':'version_ready','X-Timeline-Sequence':'12'});
    res.end(bytes);
  });
  const target=join(f.directory,'nested','result.mp4');
  await (await import('node:fs/promises')).mkdir(join(f.directory,'nested'));
  const result=await f.cli('output','download',TASK,'--file',target);
  assert.equal(result.code,0,result.output);
  assert.deepEqual(await readFile(target),bytes);
  assert.deepEqual(f.calls.map(call=>[call.method,call.url]),[
    ['GET',PREFIX],['GET',PREFIX+'/output?expected_version_id=version_ready']]);
  assert.equal(f.calls.at(-1).headers['x-local-member-token'],TOKEN);
  assert.equal(f.calls.at(-1).headers['x-workspace-id'],undefined);
  assert.equal(result.json.data.workspace_id,'workspace_from_api');
  assert.equal(result.json.data.sequence,12);
});

test('output download reports pending without requesting an unready output',async t=>{
  const f=await fixture(t,(call,res)=>send(res,200,{task:{workspace_id:'workspace_from_api',
    current_timeline_version_id:'version_pending',timeline_sequence:3,output_ready:false}}));
  const result=await f.cli('output','download',TASK,'--file',join(f.directory,'result.mp4'));
  assert.equal(result.code,3,result.output);
  assert.equal(result.json.state,'pending');
  assert.equal(f.calls.length,1);
});

test('output download rejects a timeline header mismatch before replacing an existing file',async t=>{
  const bytes=Buffer.from('new-bytes');
  const f=await fixture(t,(call,res)=>{
    if(call.url===PREFIX) return send(res,200,{task:{workspace_id:'workspace_from_api',
      current_timeline_version_id:'version_ready',timeline_sequence:12,output_ready:true}});
    res.writeHead(200,{'Content-Type':'video/mp4','Content-Length':String(bytes.length),
      'X-Timeline-Version-Id':'different_version','X-Timeline-Sequence':'12'});
    res.end(bytes);
  });
  const target=join(f.directory,'result.mp4');
  await writeFile(target,'old-bytes');
  const result=await f.cli('output','download',TASK,'--file',target);
  assert.equal(result.code,4,result.output);
  assert.equal(result.json.expected_version_id,'version_ready');
  assert.deepEqual(await readFile(target),Buffer.from('old-bytes'));
  assert.deepEqual((await readdir(f.directory)).filter(name=>name.includes('.part-')),[]);
});

test('output download removes an incomplete temporary file when byte count disagrees',async t=>{
  const bytes=Buffer.from('short');
  const f=await fixture(t,(call,res)=>{
    if(call.url===PREFIX) return send(res,200,{task:{workspace_id:'workspace_from_api',
      current_timeline_version_id:'version_ready',timeline_sequence:12,output_ready:true}});
    res.writeHead(200,{'Content-Type':'video/mp4','Content-Length':String(bytes.length+1),
      'X-Timeline-Version-Id':'version_ready','X-Timeline-Sequence':'12'});
    res.write(bytes);
    res.destroy();
  });
  const target=join(f.directory,'result.mp4');
  const result=await f.cli('output','download',TASK,'--file',target);
  assert.equal(result.code,4,result.output);
  await assert.rejects(readFile(target));
  assert.deepEqual((await readdir(f.directory)).filter(name=>name.includes('.part-')),[]);
});

for (const status of [403,409]) {
  test(`output download preserves API rejection ${status}`,async t=>{
    const f=await fixture(t,(call,res)=>call.url===PREFIX
      ? send(res,200,{task:{workspace_id:'workspace_from_api',current_timeline_version_id:'version_ready',
          timeline_sequence:12,output_ready:true}})
      : send(res,status,{detail:'output unavailable'}));
    const result=await f.cli('output','download',TASK,'--file',join(f.directory,'result.mp4'));
    assert.equal(result.code,1,result.output);
    assert.equal(result.json.http_status,status);
    assert.equal(f.calls.length,2);
  });
}

const TRACE_TURN='turn_synthetic';
const tracePayload = (overrides={}) => ({
  turn_id:TRACE_TURN,conversation_id:'conversation_synthetic',status:'completed',sequence:4,
  created_at:'2026-11-13T00:00:00Z',updated_at:'2026-11-13T00:00:01Z',
  events:[{type:'tool_end',tool_id:'read_agent_run_trace',label:'读取运行追踪',ok:true,
    associations:[{kind:'task',ref:'task_ref_hash'}],failure:undefined,
    raw_arguments:'must_not_be_printed',internal_path:'/private/secret/result.mp4'}],
  event_count:1,tool_counts:{'读取运行追踪':1},compaction_count:0,
  provider_usage:{input:4,output:2,totalTokens:6},usage_status:'known',usage_source:'provider',
  usage_ledger:{turn_count:1,usage_status_counts:{known:1,estimated:0,unknown:0},
    measured_usage:{input:4,output:2,totalTokens:6},estimated_usage:null},
  associations:[{kind:'turn',ref:'turn_ref_hash'}],business_status:'completed',evidence_candidates:[],
  started_at:'2026-11-13T00:00:00Z',ended_at:'2026-11-13T00:00:01Z',duration_ms:1000,
  failure_class:null,retry_count:0,
  ...overrides,
});

test('run trace reads a redacted turn and preserves measured provider usage without raw fields',async t=>{
  const f=await fixture(t,(_call,res)=>send(res,200,tracePayload()));
  const result=await f.cli('run','trace',TRACE_TURN);
  assert.equal(result.code,0,result.output);
  assert.equal(result.json.data.usage_status,'known');
  assert.deepEqual(result.json.data.provider_usage,{input:4,output:2,totalTokens:6});
  assert.deepEqual(result.json.data.usage_ledger.usage_status_counts,{known:1,estimated:0,unknown:0});
  assert.equal(result.json.data.events[0].raw_arguments,undefined);
  assert.equal(result.json.data.events[0].internal_path,undefined);
  assert.ok(!result.output.includes('must_not_be_printed'));
  assert.equal(f.calls[0].url,`/api/assistant/turns/${TRACE_TURN}/trace`);
});

test('task-scoped run trace reads the task snapshot before the trace and exposes timeline context',async t=>{
  const f=await fixture(t,(call,res)=>call.url===PREFIX
    ? send(res,200,{task:{workspace_id:'workspace_from_api',current_timeline_version_id:'version_trace',
        timeline_sequence:13,output_ready:true}})
    : send(res,200,tracePayload({provider_usage:null,usage_status:'unknown',usage_source:null})));
  const result=await f.cli('run','trace',TRACE_TURN,'--task',TASK);
  assert.equal(result.code,0,result.output);
  assert.equal(result.json.data.usage_status,'unknown');
  assert.equal(result.json.data.provider_usage,null);
  assert.deepEqual(result.json.data.task_snapshot,{task_id:TASK,workspace_id:'workspace_from_api',
    current_timeline_version_id:'version_trace',timeline_sequence:13,output_ready:true});
  assert.deepEqual(f.calls.map(call=>[call.method,call.url]),[
    ['GET',PREFIX],['GET',`/api/assistant/turns/${TRACE_TURN}/trace`]]);
});

test('run trace preserves an API-provided estimated usage state without inventing amounts',async t=>{
  const f=await fixture(t,(_call,res)=>send(res,200,tracePayload({usage_status:'estimated',
    provider_usage:null,usage_source:'runtime_estimate'})));
  const result=await f.cli('run','trace',TRACE_TURN);
  assert.equal(result.code,0,result.output);
  assert.equal(result.json.data.usage_status,'estimated');
  assert.equal(result.json.data.provider_usage,null);
});

test('run trace preserves redacted runtime duration and retry fields',async t=>{
  const f=await fixture(t,(_call,res)=>send(res,200,tracePayload({
    events:[{step:1,type:'tool_start',at:'2026-11-13T00:00:00.100Z',tool_name:'read_task'},
      {step:2,type:'tool_end',at:'2026-11-13T00:00:00.300Z',tool_name:'read_task',status:'failed',
        failure_class:'business_tool_failed',duration_ms:200,tool_call_ref:'opaque_ref'}],
    event_count:2,started_at:'2026-11-13T00:00:00.100Z',ended_at:'2026-11-13T00:00:00.300Z',
    duration_ms:200,failure_class:'business_tool_failed',retry_count:1,
  })));
  const result=await f.cli('run','trace',TRACE_TURN);
  assert.equal(result.code,0,result.output);
  assert.equal(result.json.data.duration_ms,200);
  assert.equal(result.json.data.retry_count,1);
  assert.equal(result.json.data.events[1].duration_ms,200);
  assert.equal(result.json.data.events[1].failure_class,'business_tool_failed');
});

test('run trace maps failed turns to a nonzero exit while retaining the redacted failure reason',async t=>{
  const f=await fixture(t,(_call,res)=>send(res,200,tracePayload({status:'failed',events:[{
    type:'tool_end',tool_id:'start_creation_execution',label:'开始制作',ok:false,
    failure:{error:'render unavailable',code:'device_unavailable',stage:'render',submission_effect:'not_submitted'},
  }]})));
  const result=await f.cli('run','trace',TRACE_TURN);
  assert.equal(result.code,1,result.output);
  assert.equal(result.json.state,'failed');
  assert.equal(result.json.data.events[0].failure.error,'render unavailable');
  assert.equal(result.json.data.events[0].failure.internal_path,undefined);
});

test('run trace keeps unknown turn results and invalid trace data nonzero',async t=>{
  let reads=0;
  const f=await fixture(t,(call,res)=>call.url.endsWith('/trace')
    ? (++reads===1 ? send(res,200,tracePayload({status:'unknown',usage_status:'unknown',provider_usage:null})) : send(res,200,{}))
    : send(res,200,{}));
  const unknown=await f.cli('run','trace',TRACE_TURN);
  assert.equal(unknown.code,4,unknown.output);
  const malformed=await f.cli('run','trace',TRACE_TURN);
  assert.equal(malformed.code,4,malformed.output);
});

test('lost cut submission only reads back the original UUID and cut parameters',async t=>{
  const path = `${PREFIX}/media-jobs`, locator = `${path}?request_id=${REQUEST}`;
  const input = {base_version_id:'original',asset_id:'asset',start_seconds:.25,end_seconds:1.25,
    preparation_request_id:'a'.repeat(32)};
  const job = {job_id:'cut_job',status:'queued',operation:'ffmpeg_execution',result_kind:'media_output',
    result_url:`${path}/cut_job`,base_version_id:'original',result:null};
  const saved = {base_version_id:'original',asset_id:'asset',start_seconds:.25,duration_seconds:1,
    preparation_request_id:input.preparation_request_id};
  let observed = saved;
  const f = await fixture(t,(call,res)=>{
    if (call.method === 'POST') return res.destroy();
    if (observed === null) return absent(res);
    return send(res,200,{request_id:REQUEST,items:[job],next_cursor:null,submitted_input:observed});
  });
  const file = join(f.directory,'cut.json');
  await writeFile(file,JSON.stringify(input));
  const submit = () => f.cli('job','submit',TASK,'--file',file,'--request-id',REQUEST);
  const recovered = await submit();
  assert.equal(recovered.code,3);
  assert.equal(recovered.json.recovered,true);
  assert.equal(recovered.json.data.job_id,'cut_job');
  assert.deepEqual(f.calls.map(({method,url})=>[method,url]),[['POST',path],['GET',locator]]);
  assert.deepEqual(f.calls[0].body,{...input,request_id:REQUEST});
  const read = await f.cli('job','request',TASK,REQUEST);
  assert.equal(read.json.submitted,false);
  assert.equal(read.json.data.job_id,'cut_job');
  observed = {...saved,duration_seconds:1.25};
  const wrong = await submit();
  assert.equal(wrong.code,1);
  assert.equal(wrong.json.data,undefined);
  observed = null;
  const unknown = await submit();
  assert.equal(unknown.code,4);
  assert.equal(unknown.json.request_locator,locator);
  assert.deepEqual(f.calls.slice(-4).map(({method,url})=>[method,url]),
    [['POST',path],['GET',locator],['POST',path],['GET',locator]]);
});

test('lost media cancellation reconciles only a cancelled original job',async t=>{
  const path = `${PREFIX}/media-jobs/job_1`;
  let status = 'cancelled', loseResponse = true;
  const f = await fixture(t,(call,res)=>call.method === 'POST' && loseResponse ? res.destroy()
    : send(res,200,{job_id:'job_1',status,result:status === 'succeeded' ? {output:'registered'} : null}));
  const cancel = () => f.cli('job','cancel',TASK,'job_1');
  const result = await cancel();
  assert.equal(result.code,0);
  assert.equal(result.json.recovered,true);
  assert.equal(result.json.data.status,'cancelled');
  status = 'running';
  const unknown = await cancel();
  assert.equal(unknown.code,4);
  assert.equal(unknown.json.data.status,'running');
  assert.deepEqual(f.calls.map(({method,url})=>[method,url]),
    [['POST',`${path}/cancel`],['GET',path],['POST',`${path}/cancel`],['GET',path]]);
  status = 'succeeded';
  loseResponse = false;
  const completed = await cancel();
  assert.equal(completed.code,1);
  assert.equal(completed.json.data.status,'succeeded');
  assert.equal(f.calls.at(-1).method,'POST');
});
