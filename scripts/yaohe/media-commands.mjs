import {constants} from 'node:fs';
import {open} from 'node:fs/promises';
import {checkArguments, id, uuid} from './arguments.mjs';
import {CliError} from './errors.mjs';
import {boundedJson} from './files.mjs';
import {jobResult} from './job-commands.mjs';
import {taskPath} from './task-binding.mjs';

const fields = ['base_version_id', 'asset_id', 'start_seconds', 'end_seconds', 'preparation_request_id'];

function cutResult(taskId, job, requestLocator, expectedBase) {
  const result = jobResult(`${taskPath(taskId)}/media-jobs`, job);
  if (job.operation !== 'ffmpeg_execution' || job.result_kind !== 'media_output'
      || job.result_url !== result.job_locator || typeof job.base_version_id !== 'string'
      || (expectedBase !== undefined && job.base_version_id !== expectedBase)) {
    throw new CliError('截取回执与原作品或时间线不一致',4,{request_locator:requestLocator});
  }
  return {...result,request_locator:requestLocator};
}

export async function readMediaRequest(api, taskId, requestId, expected) {
  const request = uuid(requestId);
  const locator = `${taskPath(taskId)}/media-jobs?request_id=${request}`;
  let envelope;
  try { envelope = await api(locator); }
  catch (error) {
    if (error.details?.http_status === 404) {
      throw new CliError('没有可核验的原媒体回执，提交状态未知',4,{...error.details,request_locator:locator});
    }
    throw new CliError(error.message,error.code,{...error.details,request_locator:locator});
  }
  const saved = envelope?.submitted_input;
  if (envelope?.request_id !== request || !Array.isArray(envelope.items) || envelope.items.length !== 1
      || !saved || typeof saved.base_version_id !== 'string') {
    throw new CliError('媒体请求回执无法核验',4,{request_locator:locator});
  }
  if (expected && (saved.base_version_id !== expected.base_version_id || saved.asset_id !== expected.asset_id
      || saved.start_seconds !== expected.start_seconds || saved.duration_seconds !== expected.end_seconds - expected.start_seconds
      || saved.preparation_request_id !== expected.preparation_request_id)) {
    throw new CliError('原媒体请求已绑定到不同输入',1,{request_locator:locator});
  }
  return {...cutResult(taskId,envelope.items[0],locator,saved.base_version_id),
    request_id:request,submitted_input:saved,submitted:false,replayed:true};
}

export async function mediaCommand(api, args) {
  const {positional,flags} = args;
  const [,command,taskId,request] = positional;
  if (command === 'request') {
    checkArguments(positional,flags,4,[]);
    return readMediaRequest(api,taskId,request);
  }
  checkArguments(positional,flags,3,['file','request-id']);
  const requestId = uuid(flags['request-id']);
  if (!flags.file) throw new CliError('截取提交需要 --file');
  let input, file;
  try {
    file = await open(flags.file,constants.O_RDONLY | constants.O_NONBLOCK);
    if (!(await file.stat()).isFile()) throw new Error();
    input = await boundedJson(file);
  } catch { throw new CliError('截取文件须是有界完整 JSON'); }
  finally { await file?.close(); }
  if (!input || typeof input !== 'object' || Object.keys(input).length !== fields.length
      || !fields.every(key => Object.hasOwn(input,key))) {
    throw new CliError('截取文件须提供版本、素材、源区间和准备回执');
  }
  id(input.base_version_id); id(input.asset_id);
  if (!Number.isFinite(input.start_seconds) || !Number.isFinite(input.end_seconds)
      || input.start_seconds < 0 || input.end_seconds <= input.start_seconds
      || typeof input.preparation_request_id !== 'string' || !/^[0-9a-f]{32}$/.test(input.preparation_request_id)) {
    throw new CliError('需要正向源区间与已核对的截取准备回执');
  }
  const path = `${taskPath(taskId)}/media-jobs`, locator = `${path}?request_id=${requestId}`;
  try {
    const job = await api(path,{method:'POST',body:{...input,request_id:requestId}});
    return {...cutResult(taskId,job,locator,input.base_version_id),request_id:requestId,submitted:true};
  } catch (error) {
    if (error.code !== 4) throw new CliError(error.message,error.code,{...error.details,request_locator:locator});
    try { return {...await readMediaRequest(api,taskId,requestId,input),submitted:true,recovered:true}; }
    catch (recovery) {
      if (recovery.code === 1 && !recovery.details?.http_status) throw recovery;
      throw new CliError('媒体提交结果未知；仅查询原请求，不自动重发',4,
        {...recovery.details,request_locator:locator});
    }
  }
}
