import {CliError} from './errors.mjs';
import {id, number, uuid, checkArguments} from './arguments.mjs';
import {taskPath} from './task-binding.mjs';
import {outcome} from './receipts.mjs';
import {constants} from 'node:fs';
import {randomUUID} from 'node:crypto';
import {open} from 'node:fs/promises';
import {boundedJson} from './files.mjs';
import {setTimeout as delay} from 'node:timers/promises';

export function executionResult(data,task,{jobId,digest,allowNotStarted=false,requireVideoReady=true} = {}) {
  const locator = `${taskPath(task)}/execution`, job = data?.job;
  if (data?.task_id !== task) throw new CliError('制作响应不属于原任务',4,{execution_locator:locator});
  if (job === null && allowNotStarted) return {code:0,state:'not_started',data,execution_locator:locator,job_id:null};
  if (!job || typeof job.id !== 'string' || !job.id || job.task_id !== task || job.kind !== 'creation_task_execution'
      || !/^[0-9a-f]{64}$/.test(job.input_digest) || !['queued','running','succeeded','failed','cancelled','interrupted'].includes(job.status)) {
    throw new CliError('制作响应缺少可核验的原作业',4,{execution_locator:locator,...(jobId ? {job_id:jobId} : {})});
  }
  if ((jobId && job.id !== jobId) || (digest && job.input_digest !== digest)) {
    throw new CliError('任务已切换制作作业或输入；不改绑原等待',4,
      {execution_locator:locator,...(jobId ? {job_id:jobId} : {}),observed_job_id:job.id});
  }
  if (requireVideoReady && job.status === 'succeeded' && data.video_ready !== true) {
    throw new CliError('制作作业已结束，但当前成片尚不可核验',4,{execution_locator:locator,job_id:job.id});
  }
  return {...outcome(job),data,execution_locator:locator,job_id:job.id};
}

const executionRequestPath = (task, requestId) => `${taskPath(task)}/execution/requests/${uuid(requestId)}`;

function executionReceipt(data, task, requestId, requested) {
  const locator = executionRequestPath(task, requestId);
  const inputs = data?.inputs;
  if (data?.request_id !== requestId || !['start','resume'].includes(data?.action)
      || !inputs || inputs.input_digest !== data.input_digest || typeof data.device_queue_active !== 'boolean'
      || (data.action === 'resume' && typeof inputs.job_id !== 'string')
      || (requested && (data.action !== requested.action
        || inputs.input_digest !== requested.inputs.input_digest
        || (Object.hasOwn(requested.inputs,'timeline_version_id')
            && inputs.timeline_version_id !== requested.inputs.timeline_version_id)
        || (data.action === 'start' ? inputs.script_id !== requested.inputs.script_id
          : inputs.job_id !== requested.inputs.job_id)))) {
    throw new CliError('制作回执无法匹配原请求',4,{request_id:requestId,request_locator:locator});
  }
  return {...executionResult(data,task,{digest:data.input_digest,requireVideoReady:false}),
    request_id:requestId,request_locator:locator,accepted:true,receipt_only:true,device_queue_active:data.device_queue_active};
}

export async function submitExecution(api, task, action, body, {requestId, previousJobId, inputs}) {
  const locator = executionRequestPath(task, requestId);
  const execution_locator = `${taskPath(task)}/execution`;
  const query = new URLSearchParams({request_id:requestId});
  if (Object.hasOwn(inputs,'timeline_version_id')) {
    query.set('expected_timeline_version_id',inputs.timeline_version_id ?? '');
  }
  if (action === 'resume') {
    query.set('expected_job_id',inputs.job_id);
    query.set('expected_input_digest',inputs.input_digest);
  }
  const requested = {action, inputs};
  try {
    const data = await api(`${taskPath(task)}/execution/${action}?${query}`,{method:'POST',body});
    // An older server ignores the query. Its direct result remains usable.
    const result = Object.hasOwn(data ?? {},'request_id')
      ? executionReceipt(data,task,requestId,requested)
      : executionResult(data,task,{digest:inputs.input_digest,...(action === 'resume' ? {jobId:previousJobId} : {})});
    return {...result,submitted:true,request_id:requestId,request_locator:locator,
      ...(previousJobId ? {previous_job_id:previousJobId,reused_job:result.job_id === previousJobId} : {})};
  } catch (error) {
    if (error.code !== 4) throw new CliError(error.message,error.code,{...error.details,execution_locator,request_id:requestId,request_locator:locator});
    try {
      return {...executionReceipt(await api(locator),task,requestId,requested),submitted:true,recovered:true};
    } catch {
      throw new CliError('制作提交结果未知，请查询原请求；未自动重发',4,
        {...error.details,execution_locator,request_id:requestId,request_locator:locator,...(previousJobId ? {job_id:previousJobId} : {})});
    }
  }
}

function executionTimeline(data) {
  const value = data.duration_consistency?.timeline_version_id;
  return value === null || typeof value === 'string' ? {timeline_version_id:value} : {};
}

export async function executionCommand(api,args) {
  const {positional:p,flags:f} = args;
  const [group,command,task,object] = p;
  const check = (length,allowed) => checkArguments(p,f,length,allowed);
  if (group === 'execution') {
    const locator = `${taskPath(task)}/execution`;
    if (command === 'preview') { check(3,[]); return {data:await api(locator+'/preview'),execution_locator:locator}; }
    if (command === 'status') {
      check(3,[]); return executionResult(await api(locator),task,{allowNotStarted:true});
    }
    if (command === 'request') {
      check(4,[]);
      const requestId = uuid(object), path = executionRequestPath(task,requestId);
      try { return {...executionReceipt(await api(path),task,requestId),submitted:false,replayed:true}; }
      catch (error) {
        if (error.details?.http_status === 404) {
          throw new CliError('没有可核验的原制作请求回执',4,{...error.details,request_id:requestId,request_locator:path});
        }
        throw new CliError(error.message,error.code,{...error.details,request_id:requestId,request_locator:path});
      }
    }
    if (command === 'start') {
      check(3,['file','request-id']); if (!f.file) throw new CliError('开始制作需要明确 --file JSON');
      let source,file;
      try {
        file = await open(f.file,constants.O_RDONLY | constants.O_NONBLOCK);
        const stat = await file.stat();
        if (!stat.isFile() || stat.size > 65536) throw new CliError('制作文件须是有界普通文件');
        source = await boundedJson(file);
      } catch { throw new CliError('制作文件须是有界完整 JSON'); }
      finally { await file?.close(); }
      if (!source || Array.isArray(source) || typeof source !== 'object'
          || Object.keys(source).some(key => !['script_id','input_digest','requirements_confirmed'].includes(key))
          || (source.script_id !== null && (typeof source.script_id !== 'string' || !source.script_id.trim()))
          || typeof source.input_digest !== 'string' || !/^[0-9a-f]{64}$/.test(source.input_digest)
          || source.requirements_confirmed !== true) {
        throw new CliError('制作文件须明确实际script_id、input_digest和requirements_confirmed:true，不自动确认或补值');
      }
      const requestId = uuid(f['request-id'] ?? randomUUID());
      const previous = executionResult(await api(locator),task,{allowNotStarted:true,requireVideoReady:false});
      const timeline = executionTimeline(previous.data);
      if (source.script_id === null) {
        if (previous.data.task_execution?.task_kind !== 'source_video_edit') {
          throw new CliError('仅服务端确认为原片制作的任务可以使用 script_id:null；请核对当前任务的制作预览');
        }
        if (!Object.hasOwn(timeline,'timeline_version_id')) {
          throw new CliError('原片任务缺少可核验的制作基准版本，未提交',4,{execution_locator:locator});
        }
      }
      return submitExecution(api,task,'start',source,{requestId,previousJobId:previous.job_id,
        inputs:{script_id:source.script_id,input_digest:source.input_digest,...timeline}});
    }
    if (command === 'resume') {
      check(3,['request-id']);
      const previous = executionResult(await api(locator),task,{requireVideoReady:false});
      return submitExecution(api,task,'resume',undefined,{requestId:uuid(f['request-id'] ?? randomUUID()),
        previousJobId:previous.job_id,inputs:{job_id:previous.job_id,input_digest:previous.data.job.input_digest,...executionTimeline(previous.data)}});
    }
    if (command === 'wait') {
      check(4,['timeout-seconds']); id(object);
      const end = Date.now()+number(f['timeout-seconds'],30,300)*1000;
      let last;
      for (;;) {
        if (last && Date.now() >= end) return last;
        let data;
        try { data = await api(locator,{timeout:Math.min(15000,Math.max(1,end-Date.now()))}); }
        catch (error) { throw new CliError(error.message,error.code,{...error.details,execution_locator:locator,job_id:object}); }
        const result = executionResult(data,task,{jobId:object});
        if (result.code !== 3 || Date.now() >= end) return result;
        last = result;
        await delay(Math.min(1000,Math.max(0,end-Date.now())));
      }
    }
  }
  throw new CliError('命令未实现或参数不匹配，请查看 --help');
}
