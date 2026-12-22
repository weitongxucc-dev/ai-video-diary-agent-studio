import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { LOCAL_MEMBER_TOKEN_HEADER, LOCAL_MEMBER_TOKEN_STORAGE_KEY } from '../local-member-auth';

beforeEach(() => {
  vi.resetModules();
  vi.unstubAllEnvs();
  window.localStorage.setItem(LOCAL_MEMBER_TOKEN_STORAGE_KEY, 'synthetic-member');
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
  window.localStorage.clear();
});

it('creation errors retain only finite submission effects for the original write', async()=>{
  const {creationPlanRequest}=await import('../api/creation-transport');
  for (const effect of ['not_submitted','rejected','unknown','invented']) {
    vi.stubGlobal('fetch',vi.fn(async()=>Response.json({detail:{reason:'原操作未确认',submission_effect:effect}},{status:409})));
    await expect(creationPlanRequest('/api/creation-tasks/task/timeline/undo',{method:'POST',body:'{}'})).rejects.toMatchObject({
      reason:'原操作未确认',submissionEffect:effect==='invented'?null:effect});
  }
});

it('binds the real task list read to the initiating member across an A to B to A switch', async () => {
  const { listCreationTasks } = await import('../api/creation-tasks');
  let finish!: () => void;
  const pending = new Promise<void>(resolve => { finish = resolve; });
  const send = vi.fn(async (_url: string, init: RequestInit) => {
    const member = new Headers(init.headers).get(LOCAL_MEMBER_TOKEN_HEADER);
    await pending;
    return Response.json({ items: [{ id: `private-${member}` }], total_count: 1 });
  });
  vi.stubGlobal('fetch', send);
  window.localStorage.setItem(LOCAL_MEMBER_TOKEN_STORAGE_KEY, 'A');
  const read = listCreationTasks();
  window.localStorage.setItem(LOCAL_MEMBER_TOKEN_STORAGE_KEY, 'B');
  await Promise.resolve();
  window.localStorage.setItem(LOCAL_MEMBER_TOKEN_STORAGE_KEY, 'A');
  finish();
  expect((await read).items.map(item => item.id)).toEqual(['private-A']);
  expect(send).toHaveBeenCalledOnce();
});

it('JSON, stream and FormData use one identity boundary without corrupting body headers', async () => {
  const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => {
    if (init?.headers && (init.headers as Record<string, string>).Accept === 'text/event-stream') {
      return new Response('data: {"type":"result","result":{"reply":"fixture"}}\n\n');
    }
    return Response.json({ transcript: '实际测试文字', fixture: true });
  });
  vi.stubGlobal('fetch', fetchMock);
  const { request, setServerAuthorizationProvider } = await import('../api/transport');
  const provider = vi.fn(async () => 'Bearer server-fixture');
  setServerAuthorizationProvider(provider);
  const { creationPlanRequest, assistantStreamRequest } = await import('../api/creation-transport');
  const { transcribeMaterialVoiceNote } = await import('../api/materials');
  const signal = new AbortController().signal;
  await request('/api/test-json');
  await creationPlanRequest('/api/test-creation');
  expect(await assistantStreamRequest('/api/test-stream', {}, vi.fn())).toEqual({ reply: 'fixture' });
  expect(await transcribeMaterialVoiceNote(new Blob(['synthetic'], { type: 'audio/wav' }), signal)).toBe('实际测试文字');
  expect(provider).not.toHaveBeenCalled();
  expect(fetchMock.mock.calls.map(call => call[0])).toEqual([
    '/api/test-json', '/api/test-creation', '/api/test-stream', '/api/voice/transcribe',
  ]);
  for (const [, init] of fetchMock.mock.calls) {
    expect(init).toMatchObject({ cache: 'no-store', headers: { [LOCAL_MEMBER_TOKEN_HEADER]: 'synthetic-member' } });
  }
  const upload = fetchMock.mock.calls[3][1]!;
  expect(upload.body).toBeInstanceOf(FormData);
  expect(upload.signal).toBe(signal);
  expect(upload.headers).not.toHaveProperty('Content-Type');
});

it('Blob media reads retain the selected source and trusted member identity', async () => {
  const fetchMock = vi.fn(async () => new Response('synthetic image'));
  vi.stubGlobal('fetch', fetchMock);
  const { readCreationTaskGraphicSource } = await import('../api/task-media');
  const signal = new AbortController().signal;
  await readCreationTaskGraphicSource('task/one', 'artifact/two', signal);
  expect(fetchMock).toHaveBeenCalledWith('/api/creation-tasks/task%2Fone/graphics/source/artifact%2Ftwo', {
    signal, cache: 'no-store', headers: { [LOCAL_MEMBER_TOKEN_HEADER]: 'synthetic-member' },
  });
});

it.each(['llm_connection_unavailable', 'llm_device_access_unavailable', null])('distinguishes a pre-send connection refusal from an unconfirmed outage (%s)', async code => {
  const failure = code ? {code, submission_effect: 'not_submitted'} : null;
  vi.stubGlobal('fetch', vi.fn(async () => new Response('data: ' + JSON.stringify({
    type: 'error', status: 503, failure,
  }) + '\n\n', {headers: {'Content-Type': 'text/event-stream'}})));
  const {assistantStreamRequest} = await import('../api/creation-transport');
  await expect(assistantStreamRequest('/api/task', {}, vi.fn())).rejects.toMatchObject({
    status: 503, code, submissionEffect: code ? 'not_submitted' : null,
  });
});

it.each(['JSON', 'stream', 'SSE error'])('preserves the typed task-version conflict from the %s response', async mode => {
  const message = '当前任务版本已变化，请重新查看选中对象后发送。';
  const fetchMock = vi.fn(async () => mode === 'SSE error' ? new Response(`data: ${JSON.stringify({
    type: 'error', status: 409, failure: {code: 'creation_task_timeline_version_conflict'}, message,
  })}\n\n`, {headers: {'Content-Type': 'text/event-stream'}}) : Response.json({detail: {
    error: 'creation_task_timeline_version_conflict', message,
  }}, {status: 409}));
  vi.stubGlobal('fetch', fetchMock);
  const {creationPlanRequest, assistantStreamRequest, CreationPlanApiError} = await import('../api/creation-transport');
  const failure = await (mode === 'JSON' ? creationPlanRequest('/api/task-conflict')
    : assistantStreamRequest('/api/task-conflict', {}, vi.fn())).catch(error => error);
  expect(failure).toBeInstanceOf(CreationPlanApiError);
  expect(failure).toMatchObject({status: 409, code: 'creation_task_timeline_version_conflict', message});
  expect(fetchMock).toHaveBeenCalledOnce();
});

it('preserves the original protocol failure reason and recovery in JSON and stream rejection consumers', async () => {
  const detail = {error:'script_review_invalid', reason:'核查报告的段落数量与实际送审稿不一致，尚不能判定正文是否通过。',
    impact:'送审稿未保存，原有草稿和采用内容保留。', repair_action:'核对原报告，修复段落数量后再核查。'};
  vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({detail}), {status:502})));
  const {creationPlanRequest, assistantStreamRequest} = await import('../api/creation-transport');
  for (const request of [()=>creationPlanRequest('/api/review'), ()=>assistantStreamRequest('/api/review',{},vi.fn())]) {
    await expect(request()).rejects.toMatchObject({code:detail.error, message:detail.reason,
      reason:detail.reason, impact:detail.impact, repairAction:detail.repair_action});
  }
});

it.each(['JSON', 'stream', 'SSE error'].flatMap(mode => [
  {mode, code: 'local_edit_not_resolved', feedback: '未能直接修改，原要求已保留。请说明要改的对象和具体改法，或在剪辑区手动调整。'},
  {mode, code: 'local_edit_invalid_style', feedback: '请检查字幕字号、描边宽度或透明度的取值，原要求已保留。'},
  {mode, code: 'local_edit_invalid_parameters', feedback: '请检查修改对象和参数，原要求已保留。'},
  {mode, code: 'local_edit_speed_sync', feedback: '这个镜头需要保持声画同步，不能只改画面速度。原要求已保留，请改选其他镜头。'},
  {mode, code: 'local_edit_source_range', feedback: '原片可用范围不足，镜头未修改。请调整原片起点或画面速度，原要求已保留。'},
]))('recognizes $code in the $mode response without exposing its raw message', async ({mode, code, feedback}) => {
  const submission_effect = 'not_submitted';
  const message = 'raw transport text';
  vi.stubGlobal('fetch', vi.fn(async () => mode === 'SSE error' ? new Response(`data: ${JSON.stringify({
    type: 'error', status: 422, failure: {code, submission_effect}, message,
  })}\n\n`) : Response.json({detail: {error: code, submission_effect, message}}, {status: 422})));
  const {creationPlanRequest, assistantStreamRequest, isLocalEditNotResolved, localEditValidationFeedback} = await import('../api/creation-transport');
  const failure = await (mode === 'JSON' ? creationPlanRequest('/api/task')
    : assistantStreamRequest('/api/task', {local_only: true}, vi.fn())).catch(cause => cause);
  expect(isLocalEditNotResolved(failure)).toBe(code === 'local_edit_not_resolved');
  expect(localEditValidationFeedback(failure)).toBe(code === 'local_edit_not_resolved' ? null : feedback);
  expect(failure).toMatchObject({status: 422, code, submissionEffect: submission_effect, message: feedback});
});

it.each(['unknown HTTP result', 'SSE without submission evidence', 'SSE after turn started'])('keeps %s unconfirmed even with the validation reason', async mode => {
  const code = 'local_edit_invalid_parameters';
  const message = 'raw transport text';
  const started = {type: 'turn_started', turn_id: 'turn-a'};
  const error = {type: 'error', status: 422, failure: {code}, message};
  const frame = (event: unknown) => `data: ${JSON.stringify(event)}\n\n`;
  vi.stubGlobal('fetch', vi.fn(async () => mode === 'unknown HTTP result'
    ? Response.json({detail: {error: code, submission_effect: 'unknown', reason: message}}, {status: 422})
    : new Response(mode === 'SSE after turn started'
      ? frame(started) + frame({...error, failure: {code, submission_effect: 'not_submitted'}})
      : frame(error))));
  const {assistantStreamRequest, localEditValidationFeedback} = await import('../api/creation-transport');
  const onEvent = vi.fn();
  const failure = await assistantStreamRequest('/api/task', {}, onEvent).catch(cause => cause);
  expect(localEditValidationFeedback(failure)).toBeNull();
  expect(failure).toMatchObject({status: 422, submissionEffect: 'unknown',
    message: '暂时无法确认本次发送。请先查看当前对话中的结果。'});
  if (mode === 'SSE after turn started') expect(onEvent).toHaveBeenCalledWith(expect.objectContaining(started));
});

it.each([null, 'another_conflict'])('leaves an ordinary SSE error unchanged for failure code %s', async code => {
  const fetchMock = vi.fn(async () => new Response(`data: ${JSON.stringify({
    type: 'error', status: 409, message: '原错误提示', ...(code ? {failure: {code}} : {}),
  })}\n\n`));
  vi.stubGlobal('fetch', fetchMock);
  const {assistantStreamRequest} = await import('../api/creation-transport');
  await expect(assistantStreamRequest('/api/task-conflict', {}, vi.fn())).rejects.toMatchObject({
    status: 409, code: null, message: '原错误提示',
  });
  expect(fetchMock).toHaveBeenCalledOnce();
});

it.each(['JSON', 'stream'])('leaves a non-target %s HTTP error unchanged', async mode => {
  const fetchMock = vi.fn(async () => Response.json({detail: {
    error: 'another_conflict', message: '不属于本次适配的提示',
  }}, {status: 409}));
  vi.stubGlobal('fetch', fetchMock);
  const {creationPlanRequest, assistantStreamRequest} = await import('../api/creation-transport');
  await expect(mode === 'JSON' ? creationPlanRequest('/api/task-conflict')
    : assistantStreamRequest('/api/task-conflict', {}, vi.fn())).rejects.toMatchObject({
    status: 409, code: 'another_conflict', message: '请求失败：409',
  });
});

it('server requests use only the existing verified provider and preserve caller cancellation', async () => {
  vi.stubGlobal('window', undefined);
  vi.stubEnv('API_PORT', '9319');
  const fetchMock = vi.fn(async () => Response.json({}));
  vi.stubGlobal('fetch', fetchMock);
  const { request, setServerAuthorizationProvider } = await import('../api/transport');
  const provider = vi.fn(async () => 'Bearer verified-server-fixture');
  setServerAuthorizationProvider(provider);
  const signal = new AbortController().signal;
  await request('/api/test-server', { signal, headers: { Authorization: 'untrusted-override' } });
  expect(provider).toHaveBeenCalledOnce();
  expect(fetchMock).toHaveBeenCalledWith('http://127.0.0.1:9319/api/test-server', expect.objectContaining({
    signal, headers: { 'Content-Type': 'application/json', Authorization: 'Bearer verified-server-fixture' },
  }));
});

it('delivers public activity and a committed workspace receipt before the final response', async () => {
  let controller!: ReadableStreamDefaultController<Uint8Array>;
  const stream = new ReadableStream<Uint8Array>({ start(sink) { controller = sink; } });
  vi.stubGlobal('fetch', vi.fn(async () => new Response(stream)));
  const {assistantStreamRequest} = await import('../api/creation-transport');
  const received = vi.fn();
  const reply = assistantStreamRequest('/api/test-stream', {}, received);
  const at = '2026-11-20T10:10:00.000Z';
  const tool = { tool_id: 1, label: '读取素材', display_target: '素材库', at };
  const events = [
    { type: 'agent_run_attached', turn_id: 'turn-1', agent_run_id: 'run-1' },
    { type: 'agent_start', at }, { type: 'text_delta', delta: '我先看素材。', at },
    { type: 'tool_start', ...tool }, { type: 'tool_progress', ...tool, progress: 0.5 },
    { type: 'tool_end', ...tool, ok: false, summary: '结果待核实', failure: { reason: '连接中断', submission_effect: 'unknown' } },
    { type: 'unknown', message: '正在回查原请求', at },
    { type: 'error', message: '本次调用未返回', at },
    { type: 'confirmation_wait', ...tool, message: '等待确认' },
    { type: 'assistant_text', text: '已经回查。', at },
    { type: 'workspace_saved', status: 'saved', task_id: 'task-1', event_id: 'edit-1' },
    { type: 'agent_end', at },
  ];
  const send = (value: unknown) => controller.enqueue(new TextEncoder().encode('data: ' + JSON.stringify(value) + '\n\n'));
  for (const event of events) send({ ...event, raw_payload: 'private' });
  await vi.waitFor(() => expect(received.mock.calls.map(([event]) => event)).toEqual(events));
  send({type: 'result', result: {reply: '完成'}});
  controller.close();
  await expect(reply).resolves.toEqual({reply: '完成'});
});
