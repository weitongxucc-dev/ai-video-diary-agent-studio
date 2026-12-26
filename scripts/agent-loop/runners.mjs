import { execFile } from 'node:child_process';
import { readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { randomUUID } from 'node:crypto';
import { maxBuffer } from './gate.mjs';

const verdicts = ['PASS','PASS WITH NOTES','BLOCK'];
const strings = { type:'array', items:{type:'string'} };
const schema = {
  type:'object', additionalProperties:false,
  required:['verdict','summary_for_owner','issues','lessons'],
  properties:{
    verdict:{type:'string',enum:verdicts}, summary_for_owner:{type:'string'},
    issues:strings, lessons:strings,
  },
};

export function reviewOf(review) {
  if (!verdicts.includes(review?.verdict) || typeof review.summary_for_owner !== 'string' ||
      !review.summary_for_owner.trim() || Object.keys(review).some(k => !schema.required.includes(k)) ||
      ![review.issues, review.lessons].every(values => Array.isArray(values) &&
        values.every(value => typeof value === 'string' && value.trim())) ||
      (review.verdict === 'BLOCK' && !review.issues.length)) {
    throw new Error('Invalid QA response');
  }
  return review;
}

export function plan(ctx, qa, id = 'preview') {
  const { cwd, spec, dir, options } = ctx;
  const engine = qa ? spec.qa_engine : spec.executor_engine;
  const model = options[qa ? 'qa-model' : 'executor-model'];
  const output = join(dir, id + '.txt');
  const schemaFile = join(dir,id + '-qa-schema.json');
  const args = engine === 'codex' ?
    ['exec','-C',cwd,'-s',qa ? 'read-only' : 'workspace-write','--ephemeral','--json',
      ...qa ? ['--output-schema',schemaFile] : [], '-o',output,...model ? ['-m',model] : [], '-'] :
    ['-p','--output-format','json','--no-session-persistence',
      ...qa ? ['--disallowedTools','Edit,Write,NotebookEdit','--json-schema',JSON.stringify(schema)] :
        ['--permission-mode','acceptEdits'], ...model ? ['--model',model] : []];
  return { engine, bin:options[engine + '-bin'], args, output, schemaFile };
}

export class RateLimit extends Error {}

function isLimited(text) {
  return /(?:^|[^a-z0-9])(?:429|rate[ _-]?limit(?:ed|ing)?|quota(?:[ _-]?exhausted)?|overloaded)(?![a-z0-9])/i.test(text);
}

function rateEvent(line) {
  if (!isLimited(line)) return false;
  if (!line.startsWith('{')) return true;
  // An executor may legitimately print source code or test names containing "429".
  return /"(?:is_error|error)"\s*:\s*(?:true|"|\{)|"(?:type|subtype)"\s*:\s*"(?:error|turn.failed|error_[^"]+)"/.test(line);
}

export function call(cwd, bin, args, input = '', acceptedCodes = []) {
  const nodeScript = /\.[cm]?js$/i.test(bin);
  return new Promise((resolve,reject) => {
    let limited = false;
    const child = execFile(nodeScript ? process.execPath : bin, nodeScript ? [bin,...args] : args,
      {cwd,encoding:'utf8',maxBuffer}, (error, stdout, stderr) => {
        if (limited || isLimited(stderr) || (error && isLimited(stdout)) ||
            (input && stdout.trim().split('\n').some(rateEvent))) return reject(new RateLimit(bin));
        if (error && !acceptedCodes.includes(error.code)) {
          return reject(new Error([bin,error.signal ?? error.code,(stderr || stdout).slice(-1200)].join(' ')));
        }
        resolve(acceptedCodes.length ? {code:error?.code ?? 0, text:stdout.trim()} : stdout.trim());
      });
    if (input) {
      // Stop the headless client before its own backoff/retry loop can run.
      let tail = '';
      child.stdout.setEncoding('utf8').on('data', chunk => {
        const lines = (tail + chunk).split('\n');
        tail = lines.pop();
        if (lines.some(rateEvent)) {
          limited = true;
          child.kill('SIGKILL');
        }
      });
      child.stderr.setEncoding('utf8').on('data', chunk => {
        if (isLimited(chunk)) {
          limited = true;
          child.kill('SIGKILL');
        }
      });
    }
    child.stdin.on('error', err => {
      if (err.code !== 'EPIPE') reject(err);
    });
    child.stdin.end(input);
  });
}

export async function runEngine(ctx, state, qa) {
  const { engine, bin, args, output, schemaFile } = plan(ctx, qa, randomUUID());
  if (qa && engine === 'codex') writeFileSync(schemaFile, JSON.stringify(schema),{flag:'wx'});
  const prompt = [
    '遵守根 AGENTS.md。只处理指定施工单 ' + ctx.specPath + '，基线 ' + ctx.base + '。',
    '禁止提交、推送、操作 PR、调用其他代理或改动断点。保留已有工作和用户文件。',
    qa ? '按 .agents/roles/qa.md 只读检查全部差异，禁止写文件。只返回符合 schema 的 JSON，issues 每项写明路径、行号和整改要求。' :
      '按 .agents/roles/executor.md 施工。严格遵守授权路径。核对现场，接续未完成工作，禁止重复已完成操作。不得删除或改写无关脏文件。',
    JSON.stringify(ctx.spec),
    '第 ' + state.round + ' 轮。' + (qa ? JSON.stringify(state.reports) : JSON.stringify(state.feedback)),
    ctx.source,
  ].join('\n');
  const raw = await call(ctx.cwd,bin,args,prompt);
  // Inspect error events only. Command transcripts may themselves contain limit examples.
  if (engine === 'codex') {
    for (const line of raw.split('\n').filter(Boolean)) {
      const event = JSON.parse(line);
      if (event.error || event.type === 'error' || event.type === 'turn.failed') {
        if (isLimited(line)) throw new RateLimit(engine);
        throw new Error('Codex error: ' + line.slice(-1000));
      }
    }
    if (qa) return reviewOf(JSON.parse(readFileSync(output,'utf8')));
  } else {
    const response = JSON.parse(raw);
    if (response.is_error || response.error || (response.subtype && response.subtype !== 'success')) {
      if (isLimited(raw)) throw new RateLimit(engine);
      throw new Error('Claude error: ' + raw.slice(-1000));
    }
    if (qa) return reviewOf(response.structured_output ?? (typeof response.result === 'string' ?
      JSON.parse(response.result) : response));
  }
}
