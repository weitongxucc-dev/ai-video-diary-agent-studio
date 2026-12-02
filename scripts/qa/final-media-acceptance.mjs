#!/usr/bin/env node
import { cp, mkdir, readFile, writeFile } from 'node:fs/promises';
import { existsSync } from 'node:fs';
import { spawn } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { join, resolve } from 'node:path';

const root = resolve(process.env.FINAL_MEDIA_QA_ROOT ?? `/tmp/yaohe-final-media-${Date.now()}`);
const packagePath = resolve(process.env.FINAL_MEDIA_PACKAGE ?? '/tmp/yaohe-289-final-20261203/mac-arm64/Yaohe Studio.app');
const profilePath = resolve(process.env.FINAL_MEDIA_PROFILE ?? '/tmp/yaohe-289-final-userdata-20261203/device-resource-profile.json');
const databasePath = resolve(process.env.FINAL_MEDIA_DATABASE ?? join(root, 'data', 'studio.sqlite3'));
const sourceAssetId = process.env.FINAL_MEDIA_ASSET_ID ?? 'asset_e41c0b8588ba78e6';
const memberToken = process.env.FINAL_MEDIA_MEMBER_TOKEN;
const preparationRequestId = process.env.FINAL_MEDIA_PREPARATION_REQUEST_ID ?? '3df4ab9fc62d4537b56ffa9d42e48ddb';
const sourceStart = Number(process.env.FINAL_MEDIA_START_SECONDS ?? '289.371');
const sourceEnd = Number(process.env.FINAL_MEDIA_END_SECONDS ?? '291.371');
const webPort = Number(process.env.FINAL_MEDIA_WEB_PORT ?? '0');

if (!memberToken) throw new Error('FINAL_MEDIA_MEMBER_TOKEN is required');

const evidence = { root, packagePath, profilePath, databasePath, steps: [], ports: {}, processes: {}, artifact: null };
await mkdir(join(root, 'data'), { recursive: true });
await mkdir(join(root, 'output'), { recursive: true });
await mkdir(join(root, 'drafts'), { recursive: true });
await mkdir(join(root, 'temporary'), { recursive: true });

function record(step, value) { evidence.steps.push({ step, ...value }); }
function headers(extra = {}) { return { 'content-type': 'application/json', 'x-local-member-token': memberToken, ...extra }; }
async function request(base, path, init = {}) {
  const response = await fetch(`${base}${path}`, { ...init, headers: headers(init.headers) });
  const text = await response.text();
  let body;
  try { body = text ? JSON.parse(text) : null; } catch { body = text; }
  if (!response.ok) {
    const error = new Error(`HTTP ${response.status} ${path}`);
    error.status = response.status;
    error.body = body;
    throw error;
  }
  return body;
}
async function waitForUrl(base, path, timeoutMs = 90000) {
  const end = Date.now() + timeoutMs;
  while (Date.now() < end) {
    try { return await request(base, path); } catch { await new Promise(resolveWait => setTimeout(resolveWait, 1000)); }
  }
  throw new Error(`Timed out waiting for ${path}`);
}
function parsePorts(text) {
  const api = text.match(/Starting API server on port (\d+)/)?.[1];
  const web = text.match(/Starting Next(?:\.js)? server on port (\d+)/)?.[1];
  return { api: api ? Number(api) : null, web: web ? Number(web) : null };
}
async function main() {
  const userData = resolve(process.env.FINAL_MEDIA_USER_DATA ?? join(root, 'userData'));
  await mkdir(userData, { recursive: true });
  await cp(profilePath, join(userData, 'device-resource-profile.json'));
  const evidenceDir = join(resolve(profilePath, '..'), 'resource-profile-evidence');
  if (existsSync(evidenceDir)) await cp(evidenceDir, join(userData, 'resource-profile-evidence'), { recursive: true });
  const identityPath = join(resolve(profilePath, '..'), 'device-identity.generated.json');
  const identity = existsSync(identityPath) ? JSON.parse(await readFile(identityPath, 'utf8')) : null;
  const profileDocument = JSON.parse(await readFile(profilePath, 'utf8'));
  const profileDeviceId = profileDocument.device?.device_id;
  const envFile = [
    `DATABASE_PATH=${databasePath}`,
    `VIDEO_INBOX_PATH=${process.env.FINAL_MEDIA_INBOX_PATH ?? '/tmp'}`,
    `VIDEO_OUTPUT_PATH=${join(root, 'output')}`,
    `DRAFT_OUTPUT_PATH=${join(root, 'drafts')}`,
    `TEMPORARY_ROOT_PATH=${join(root, 'temporary')}`,
    `DEVICE_RESOURCE_PROFILE_PATH=${join(userData, 'device-resource-profile.json')}`,
    ...(identity ? [`DEVICE_ID=${identity.device_id}`, `DEVICE_PROOF=${identity.proof}`] : profileDeviceId ? [`DEVICE_ID=${profileDeviceId}`] : []),
    `AUTH_MODE=local`,
  ].join('\n') + '\n';
  await writeFile(join(userData, '.env'), envFile, { mode: 0o600 });

  const logPath = join(root, 'desktop.log');
  const launchArgs = [`--user-data-dir=${userData}`, ...(webPort ? [`--local-web-port=${webPort}`] : []), '--disable-gpu'];
  const child = spawn(join(packagePath, 'Contents/MacOS/Yaohe Studio'), launchArgs, { detached: true, stdio: ['ignore', 'pipe', 'pipe'] });
  evidence.processes.desktopPid = child.pid;
  let log = '';
  const append = chunk => { log += chunk.toString(); };
  child.stdout.on('data', append); child.stderr.on('data', append);
  const logTimer = setInterval(() => writeFile(logPath, log), 500);
  try {
    const end = Date.now() + 120000;
    let ports = { api: null, web: null };
    while (Date.now() < end && (!ports.api || !ports.web)) {
      ports = parsePorts(log);
      await new Promise(resolveWait => setTimeout(resolveWait, 500));
    }
    if (!ports.api) throw new Error('API port not found in desktop log');
    evidence.ports = ports;
    const api = `http://127.0.0.1:${ports.api}`;
    const status = await waitForUrl(api, '/api/device/resource-preparations');
    record('resource_preparation', { status });

    const scopeId = `draft:${randomUUID()}`;
    const conversation = await request(api, '/api/assistant/conversations/current', { method: 'POST', body: JSON.stringify({ scope_kind: 'home', scope_id: scopeId, title: '最终媒体验收' }) });
    const currentConversation = await request(api, `/api/assistant/conversations/${conversation.id}`);
    const draftText = '请确认当前素材并准备一个最小两秒媒体任务。';
    const savedDraft = await request(api, `/api/assistant/conversations/${conversation.id}`, { method: 'PATCH', body: JSON.stringify({ draft_text: draftText, expected_draft_version: currentConversation.draft_version }) });
    record('conversation', { id: conversation.id });
    const turn = await request(api, '/api/assistant/plan/turn', { method: 'POST', body: JSON.stringify({ message: draftText, conversation_id: conversation.id, client_request_id: randomUUID(), expected_draft_version: savedDraft.draft_version }) });
    record('creation_request', { creation_request: turn.creation_request ?? null, plan_preview: turn.plan_preview ?? null });

    const source = await request(api, '/api/source-tasks', { method: 'POST', body: JSON.stringify({ request_id: randomUUID(), asset_id: sourceAssetId, expected_asset_updated_at: process.env.FINAL_MEDIA_ASSET_UPDATED_AT, source_start_seconds: sourceStart, source_end_seconds: sourceEnd, name: '最终媒体验收', aspect_ratio: '9:16', preserve_audio: true }) });
    record('source_task', { taskId: source.task_id, source });
    const mediaRequestId = randomUUID();
    const media = await request(api, `/api/creation-tasks/${source.task_id}/media-jobs`, { method: 'POST', body: JSON.stringify({ request_id: mediaRequestId, base_version_id: source.timeline_version_id, asset_id: sourceAssetId, start_seconds: sourceStart, end_seconds: sourceEnd, preparation_request_id: preparationRequestId }) });
    record('media_submit', { requestId: mediaRequestId, media });
    const job = await waitForUrl(api, `/api/creation-tasks/${source.task_id}/media-jobs/${media.job_id}`, 180000);
    record('job_readback', { job });
    evidence.artifact = job.result_url ?? null;
  } catch (error) {
    record('failure', { message: error.message, status: error.status ?? null, body: error.body ?? null });
    throw error;
  } finally {
    clearInterval(logTimer); await writeFile(logPath, log);
    if (child.pid && child.exitCode === null) { try { process.kill(-child.pid, 'SIGTERM'); } catch {} }
    await writeFile(join(root, 'final-acceptance.json'), JSON.stringify(evidence, null, 2));
  }
}
main().catch(error => { console.error(JSON.stringify({ ok: false, error: error.message, evidence: join(root, 'final-acceptance.json') })); process.exitCode = 1; });
