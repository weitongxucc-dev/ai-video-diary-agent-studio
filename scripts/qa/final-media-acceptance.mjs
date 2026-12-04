#!/usr/bin/env node
import { cp, mkdir, readFile, writeFile } from 'node:fs/promises';
import { existsSync } from 'node:fs';
import { spawn, execFileSync } from 'node:child_process';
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
const sourceRoot = resolve(process.env.FINAL_MEDIA_SOURCE_ROOT ?? '/Volumes/Dujiangyan-VM/AI视频日记/app-data/qa-aa544172-playback.cA44AQBG/video-inbox');
const sourceFileName = process.env.FINAL_MEDIA_SOURCE_FILE ?? 'discovery-e41b95f568021446-6e1beee861c1f9e0e9cd544f314568f7f73f76ab9798c8bfe89776cefaba08a1.mp4';
const inboxPath = resolve(process.env.FINAL_MEDIA_INBOX_PATH ?? sourceRoot);
const rebindEnabled = process.env.FINAL_MEDIA_REBIND !== 'false';
const copyProfile = process.env.FINAL_MEDIA_COPY_PROFILE !== 'false';
const copyIdentity = process.env.FINAL_MEDIA_COPY_IDENTITY !== 'false';
const confirmCopy = process.env.FINAL_MEDIA_CONFIRM_COPY === 'true';
const materialExecutionMode = process.env.FINAL_MEDIA_MATERIAL_EXECUTION_MODE ?? 'scheduled';
const waitForProbe = process.env.FINAL_MEDIA_WAIT_FOR_PROBE !== 'false';

if (!memberToken) throw new Error('FINAL_MEDIA_MEMBER_TOKEN is required');

const evidence = { root, packagePath, profilePath, databasePath, steps: [], ports: {}, processes: {}, artifact: null };
await mkdir(join(root, 'data'), { recursive: true });
await mkdir(join(root, 'output'), { recursive: true });
await mkdir(join(root, 'drafts'), { recursive: true });
await mkdir(join(root, 'temporary'), { recursive: true });
await mkdir(inboxPath, { recursive: true });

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
async function listAllMaterials(base) {
  const assets = [];
  for (let offset = 0; ; offset += 100) {
    const page = await request(base, `/api/production/materials?limit=100&offset=${offset}`);
    assets.push(...(page.assets ?? page.items ?? []));
    if (!page.has_more && !page.hasMore) return { ...page, assets, items: assets };
  }
}
function parsePorts(text) {
  const api = text.match(/Starting API server on port (\d+)/)?.[1];
  const web = text.match(/Starting Next(?:\.js)? server on port (\d+)/)?.[1];
  return { api: api ? Number(api) : null, web: web ? Number(web) : null };
}
async function main() {
  const userData = resolve(process.env.FINAL_MEDIA_USER_DATA ?? join(root, 'userData'));
  await mkdir(userData, { recursive: true });
  const evidenceDir = join(resolve(profilePath, '..'), 'resource-profile-evidence');
  const identityPath = join(resolve(profilePath, '..'), 'device-identity.generated.json');
  const identity = copyIdentity && existsSync(identityPath) ? JSON.parse(await readFile(identityPath, 'utf8')) : null;
  if (copyProfile) {
    const targetProfile = join(userData, 'device-resource-profile.json');
    if (resolve(profilePath) !== resolve(targetProfile)) await cp(profilePath, targetProfile);
    const targetEvidence = join(userData, 'resource-profile-evidence');
    if (existsSync(evidenceDir) && resolve(evidenceDir) !== resolve(targetEvidence)) {
      await cp(evidenceDir, targetEvidence, { recursive: true });
    }
  }
  if (copyIdentity && existsSync(identityPath)) {
    const targetIdentity = join(userData, 'device-identity.generated.json');
    if (resolve(identityPath) !== resolve(targetIdentity)) await cp(identityPath, targetIdentity);
  }
  const profileDocument = copyProfile ? JSON.parse(await readFile(profilePath, 'utf8')) : null;
  const profileDeviceId = profileDocument?.device?.device_id;
  const envFile = [
    `DATABASE_PATH=${databasePath}`,
    `VIDEO_INBOX_PATH=${inboxPath}`,
    `VIDEO_OUTPUT_PATH=${join(root, 'output')}`,
    `DRAFT_OUTPUT_PATH=${join(root, 'drafts')}`,
    `TEMPORARY_ROOT_PATH=${join(root, 'temporary')}`,
    ...(copyProfile ? [`DEVICE_RESOURCE_PROFILE_PATH=${join(userData, 'device-resource-profile.json')}`] : []),
    ...(identity ? [`DEVICE_ID=${identity.device_id}`, `DEVICE_PROOF=${identity.proof}`] : profileDeviceId ? [`DEVICE_ID=${profileDeviceId}`] : []),
    `MATERIAL_EXECUTION_MODE=${materialExecutionMode}`,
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

    // Rebind the real registered media through the supported intake boundary.
    // The isolated database may still point at the source workstation volume.
    if (rebindEnabled) {
      const paths = JSON.parse(execFileSync('sqlite3', ['-json', databasePath, 'SELECT file_path FROM material_assets;'], { encoding: 'utf8' }));
      for (const row of paths) {
        const oldPath = resolve(row.file_path);
        if (!oldPath.startsWith(`${sourceRoot}/`)) continue;
        const target = join(inboxPath, oldPath.slice(sourceRoot.length + 1));
        if (target === oldPath) continue;
        await mkdir(resolve(target, '..'), { recursive: true });
        await cp(oldPath, target);
      }
    }
    const fixtureFileName = `qa-final-${randomUUID()}.mp4`;
    await cp(join(sourceRoot, sourceFileName), join(inboxPath, fixtureFileName));
    if (rebindEnabled && sourceRoot !== inboxPath) {
      const rebindOperation = `final-media-${randomUUID().replaceAll('-', '')}`;
      const rebind = await request(api, '/api/production/materials/intake/rebind/prepare', {
        method: 'POST',
        body: JSON.stringify({ old_directory: sourceRoot, new_directory: inboxPath, operation_id: rebindOperation }),
      });
      record('material_rebind_prepare', { rebind });
      await request(api, '/api/production/materials/intake/rebind/commit', {
        method: 'POST',
        body: JSON.stringify({ operation_id: rebindOperation, manifest_sha256: rebind.manifest_sha256 }),
      });
    }
    // The first scan records the newly copied revision as an observing/pending
    // file. Confirmation is then written through the formal copy boundary.
    await request(api, '/api/production/materials/intake/scan', { method: 'POST' });
    if (confirmCopy) {
      const intake = await request(api, '/api/production/materials/intake');
      const fixturePath = intake.pending_files?.find(item => item.relative_path === fixtureFileName);
      if (!fixturePath) {
        const error = new Error('Final media fixture was not exposed as a pending copy');
        error.body = { configuredDirectory: intake.configured_directory, boundDirectory: intake.bound_directory,
          directoryState: intake.directory_state, pendingFiles: intake.pending_files };
        throw error;
      }
      await request(api, '/api/production/materials/intake/copy-complete', {
        method: 'POST',
        body: JSON.stringify({ ...fixturePath, confirmation_source: 'manual' }),
      });
    }
    await request(api, '/api/production/materials/intake/scan', { method: 'POST' });
    // The library search query is intentionally not used here. Its matching
    // fields can vary by product revision, while file_name is the stable
    // material identity required by this acceptance.
    let discovered = await listAllMaterials(api);
    let discoveredAsset = discovered.items?.find(item => item.file_name === fixtureFileName) ?? discovered.items?.[0];
    if (!discoveredAsset?.id) {
      const roots = await request(api, '/api/production/materials/discovery/roots');
      const root = roots.roots.find(item => item.display_path === '/Volumes/Dujiangyan-VM');
      if (!root) throw new Error('Formal material discovery root is unavailable');
      const latest = await request(api, '/api/production/materials/discovery/latest');
      if (latest && ['scanning', 'paused'].includes(latest.state)) {
        await request(api, `/api/production/materials/discovery/${latest.id}/control`, { method: 'POST', body: JSON.stringify({ action: 'cancel' }) });
      }
      const exclusions = [
        '/Volumes/Dujiangyan-VM/AI视频日记/repositories',
        '/Volumes/Dujiangyan-VM/AI视频日记/node_modules',
        '/Volumes/Dujiangyan-VM/AI视频日记/.git',
      ];
      const session = await request(api, '/api/production/materials/discovery', { method: 'POST', body: JSON.stringify({ root_ids: [root.id], exclusions }) });
      const sessionId = session.id;
      let snapshot = session;
      for (let attempt = 0; attempt < 1000 && snapshot.state !== 'completed'; attempt += 1) {
        snapshot = await request(api, `/api/production/materials/discovery/${sessionId}/advance`, { method: 'POST' });
        if (snapshot.state !== 'completed') await new Promise(resolveWait => setTimeout(resolveWait, 100));
      }
      const candidate = snapshot.candidates?.find(item => item.file_name === fixtureFileName);
      if (!candidate) {
        const error = new Error('Formal material discovery did not find the fixture asset');
        error.body = { state: snapshot.state, visitedCount: snapshot.visited_count, skippedCount: snapshot.skipped_count, totalCount: snapshot.total_count, issues: snapshot.issues };
        throw error;
      }
      await request(api, `/api/production/materials/discovery/${sessionId}/receive`, { method: 'POST', body: JSON.stringify({ candidate_ids: [candidate.id] }) });
      discovered = await listAllMaterials(api);
      discoveredAsset = discovered.items?.find(item => item.file_name === fixtureFileName) ?? discovered.items?.[0];
    }
    if (!discoveredAsset?.id) throw new Error('Formal material intake did not create the fixture asset');
    const activeAssetId = discoveredAsset.id;
    await request(api, `/api/production/materials/${activeAssetId}/intake/retry`, { method: 'POST' });
    const readyUntil = Date.now() + 120000;
    let material = null;
    while (Date.now() < readyUntil) {
      material = await request(api, `/api/production/materials/${activeAssetId}`);
      if (material.analysis_status === 'ready') break;
      await new Promise(resolveWait => setTimeout(resolveWait, 1000));
    }
    if (!material || material.analysis_status !== 'ready') {
      const error = new Error('Material analysis did not reach ready state');
      error.body = material;
      throw error;
    }
    record('material_analysis', { assetId: activeAssetId, analysisStatus: material.analysis_status, updatedAt: material.updated_at, path: material.path, fixtureFileName });

    const mediaPreparationRequestId = randomUUID();
    const prepared = await request(api, '/api/device/resource-preparations', {
      method: 'POST',
      body: JSON.stringify({ request_id: mediaPreparationRequestId, kind: 'cpu', shape: {
        width_px: 1920, height_px: 1080, frame_rate: 30, duration_seconds: 1,
        clip_count: 1, audio_input_count: 1, sample_rate: 48000, channels: 2,
        source_bytes: material.size_bytes, source_width_px: 1920, source_height_px: 1080,
        measure_mp4_cut: true,
      } }),
    });
    const preparationId = prepared.id ?? prepared.request_id ?? mediaPreparationRequestId;
    record('media_preparation_requested', { requestId: mediaPreparationRequestId, preparationId, preparation: prepared });
    const preparationUntil = Date.now() + 120000;
    let preparation = prepared;
    while (Date.now() < preparationUntil && !['done', 'failed', 'cancelled'].includes(preparation.state)) {
      await new Promise(resolveWait => setTimeout(resolveWait, 1000));
      preparation = await request(api, `/api/device/resource-preparations/${preparationId}`);
    }
    if (preparation.state !== 'done') {
      const error = new Error(`Media preparation did not complete: ${preparation.state}`);
      error.body = preparation;
      throw error;
    }
    const finalizedPreparation = await request(api, `/api/device/resource-preparations/${preparationId}/finalize`, { method: 'POST' });
    record('media_preparation', { requestId: mediaPreparationRequestId, preparationId, preparation: finalizedPreparation });

    // The material card can report analysis_status=ready before the scheduled
    // hash/probe stages have committed the immutable facts required by bound
    // media execution. Wake that worker explicitly and wait for the same
    // database checkpoint the production path verifies.
    if (waitForProbe) {
      await request(api, '/api/production/materials/intake/scan', { method: 'POST' });
      const probeUntil = Date.now() + 120000;
      let probeState = null;
      while (Date.now() < probeUntil) {
        const rows = JSON.parse(execFileSync('sqlite3', ['-json', databasePath,
          `SELECT f.provisional_revision, f.attempted_digest,
                  (SELECT COUNT(*) FROM material_analysis_checkpoints c
                   WHERE c.workspace_id=f.workspace_id AND c.asset_id='${activeAssetId}'
                     AND c.source_sha256=f.attempted_digest
                     AND c.unit_key LIKE 'probe-meta:v%') AS probe_count
             FROM material_ingestion_files f
             JOIN material_assets a ON a.workspace_id=f.workspace_id AND a.file_path=f.file_path
            WHERE a.id='${activeAssetId}'`], { encoding: 'utf8' }));
        probeState = rows[0] ?? null;
        if (probeState?.provisional_revision && probeState.attempted_digest && Number(probeState.probe_count) > 0) break;
        await request(api, '/api/production/materials/intake/scan', { method: 'POST' });
        await new Promise(resolveWait => setTimeout(resolveWait, 1000));
      }
      if (!probeState?.provisional_revision || !probeState?.attempted_digest || Number(probeState.probe_count) === 0) {
        const error = new Error('Material probe checkpoint did not reach ready state');
        error.body = probeState;
        throw error;
      }
      record('material_probe', { assetId: activeAssetId, ...probeState });
    }

    const scopeId = 'home';
    const conversation = await request(api, '/api/assistant/conversations/current', { method: 'POST', body: JSON.stringify({ scope_kind: 'home', scope_id: scopeId, title: '最终媒体验收' }) });
    record('conversation', { id: conversation.id });
    const goal = '使用当前已分析素材生成一个一秒横屏最小测试片，保留原声并输出 MP4。';
    const creation = await request(api, '/api/creation-requests', {
      method: 'POST',
      body: JSON.stringify({
        goal, name: '最终媒体验收', request_key: randomUUID(), target_count: 1,
        language: 'zh-CN', aspect_ratio: '16:9', duration_target_seconds: 1,
        duration_mode: 'exact', presenter_share_target: 0, lipsync_quality: 'high',
        output_relation: 'single', material_scope: 'workspace_library',
        intent: { kind: 'goal_delegation', topic_title: '最终媒体验收' },
      }),
    });
    const window = await request(api, `/api/creation-requests/${creation.id}/windows`, {
      method: 'POST',
      body: JSON.stringify({ expected_revision: creation.revision, goals: [{ goal, name: '最终媒体验收', requirements: { language: 'zh-CN', aspect_ratio: '16:9', duration_target_seconds: 1, presenter_share_target: 0, lipsync_quality: 'high' } }] }),
    });
    const confirmed = await request(api, `/api/creation-requests/${creation.id}/windows/${window.current_window.id}/confirm`, {
      method: 'POST',
      body: JSON.stringify({ expected_revision: window.revision, input_fingerprint: window.current_window.input_fingerprint, adoption_kind: 'manual' }),
    });
    record('creation_request', { creation_request: confirmed });

    const source = await request(api, '/api/source-tasks', { method: 'POST', body: JSON.stringify({ request_id: randomUUID(), asset_id: activeAssetId, expected_asset_updated_at: material.updated_at, source_start_seconds: 0, source_end_seconds: 1, name: '最终媒体验收', aspect_ratio: '16:9', preserve_audio: true }) });
    record('source_task', { taskId: source.task_id, source });
    const mediaRequestId = randomUUID();
    const media = await request(api, `/api/creation-tasks/${source.task_id}/media-jobs`, { method: 'POST', body: JSON.stringify({ request_id: mediaRequestId, base_version_id: source.timeline_version_id, asset_id: activeAssetId, start_seconds: 0.25, end_seconds: 0.75, preparation_request_id: preparationId }) });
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
