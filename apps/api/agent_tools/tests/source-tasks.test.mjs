import test from 'node:test';
import assert from 'node:assert/strict';
import {createDiaryTools} from '../diary_tools.ts';
import {registerSourceTasks} from '../diary/source-tasks.ts';
import {createEvidenceCutReader} from '../materials/evidence-cuts.ts';
import {BusinessRequestError, BusinessResultUnknown} from '../diary/transport.ts';
import {createTaskContext} from '../diary/task-context.ts';

function setup(request, source = {turnId: 'original-turn', inputId: 'original-input'}) {
  const tools = {};
  const readActionSource = () => source;
  registerSourceTasks({registerTool: tool => tools[tool.name] = tool}, {
    request, readActionSource, evidenceCuts: createEvidenceCutReader(request, readActionSource),
  });
  return {tools, source};
}
const params = {asset_id: 'video', name: '原片', aspect_ratio: '16:9', preserve_audio: true};
const asset = {media_type: 'video', duration_seconds: 9.234, updated_at: '2026-11-09T01:00:00Z'};

test('source request keeps actual fractional duration and fixed input identity across calls', async () => {
  const writes = [];
  const {tools} = setup(async (path, init) => {
    if (path.endsWith('/input')) return null;
    if (!init) return asset;
    assert.match(path, /assistant_turn_id=original-turn/);
    const payload = JSON.parse(init.body);
    writes.push(payload);
    return {request_id: payload.request_id, status: 'created', task_id: 'persisted-task'};
  });
  const first = await tools.create_source_task.execute('call-one', params);
  const again = await tools.create_source_task.execute('different-model-call', params);
  assert.equal(first.details.receipt.task_id, 'persisted-task');
  assert.equal(again.details.receipt.request_id, first.details.receipt.request_id);
  assert.equal(writes[0].source_end_seconds, 9.234);
  assert.equal(writes[0].expected_asset_updated_at, asset.updated_at);
  assert.deepEqual(writes[1], writes[0]);
});

test('only a matching created receipt with a settled delivery choice ends the tool batch', async () => {
  for (const [intent, mismatch, terminal] of [
    ['render_adopted', false, true], ['save_only', false, true], ['pending_edits', false, false],
    [undefined, false, false], ['render_adopted', true, false],
  ]) {
    const {tools} = setup(async (path, init) => {
      if (path.endsWith('/input')) return null;
      if (!init) return asset;
      const payload = JSON.parse(init.body);
      return {request_id: mismatch ? 'other' : payload.request_id, status:'created',
        task_id:'task', timeline_version_id:'timeline', plan_id:'plan', delivery_intent:intent};
    });
    const result = await tools.create_source_task.execute('create', {...params, delivery_intent:intent});
    assert.equal(result.terminate === true, terminal);
  }
});

test('lost source response exposes original query, and reads the committed result', async () => {
  let receipt;
  const {tools} = setup(async (path, init) => {
    if (path.endsWith('/input')) return null;
    if (path.startsWith('/api/production/materials/')) return asset;
    if (init) {
      receipt = {request_id: JSON.parse(init.body).request_id, task_id: 'actual-task', status: 'created'};
      throw new TypeError('response lost after commit');
    }
    assert.equal(path, `/api/source-tasks/${receipt.request_id}`);
    return receipt;
  });
  await assert.rejects(tools.create_source_task.execute('create', params), error => {
    assert.ok(error instanceof BusinessResultUnknown);
    assert.equal(error.businessFailure.request_id, receipt.request_id);
    assert.equal(error.businessFailure.submission_effect, 'unknown');
    return true;
  });
  assert.deepEqual((await tools.read_source_task.execute('read', {})).details.receipt, receipt);
});

test('a missing receipt stays unknown and an input change during source read cannot write', async () => {
  let writes = 0;
  const source = {turnId: 'turn', inputId: 'first-input'};
  const {tools} = setup(async (path, init) => {
    if (path.endsWith('/input')) return null;
    if (init) writes++;
    if (path.startsWith('/api/source-tasks/')) throw new BusinessRequestError('not found', 404);
    source.inputId = 'changed-input';
    return asset;
  }, source);
  assert.equal((await tools.read_source_task.execute('read', {})).details.status, 'not_found');
  await assert.rejects(tools.create_source_task.execute('create', params), /输入已变化/);
  assert.equal(writes, 0);
});

test('unknown source input cannot be rebound and survives a new tool runtime', async () => {
  const original = {...params, delivery_intent: 'save_only'};
  let frozen, posts = 0;
  const request = async (path, init) => {
    if (path.endsWith('/input')) return frozen ? {payload: frozen} : null;
    if (path.startsWith('/api/production/materials/')) return asset;
    if (init) {
      const body = JSON.parse(init.body);
      if (frozen) assert.deepEqual(body, frozen);
      frozen = body;
      posts++;
      if (posts === 1) throw new TypeError('lost original response');
      return {request_id: frozen.request_id, task_id: 'same-task', delivery_intent: frozen.delivery_intent};
    }
    return {request_id: frozen.request_id, task_id: 'same-task'};
  };
  const first = setup(request);
  await assert.rejects(first.tools.create_source_task.execute('first', original), BusinessResultUnknown);
  await assert.rejects(first.tools.create_source_task.execute('changed', {...original, preserve_audio: false}), /原参数/);
  await assert.rejects(first.tools.create_source_task.execute('changed-intent', {...original, delivery_intent: 'render_adopted'}), /原参数/);
  assert.equal(posts, 1);
  const reopened = setup(async (path, init) => {
    assert.ok(!path.startsWith('/api/production/materials/'), 'recovery must not substitute a new asset revision');
    return request(path, init);
  });
  await assert.rejects(reopened.tools.create_source_task.execute('changed-intent', params), /持久输入/);
  const resumed = (await reopened.tools.create_source_task.execute('resume', original)).details;
  assert.equal(resumed.receipt.task_id, 'same-task');
  assert.equal(resumed.receipt.delivery_intent, 'save_only');
  assert.match(resumed.instruction, /暂不出片/);
  first.source.inputId = 'new-input';
  const readback = await first.tools.read_source_task.execute('read-old', {request_id: frozen.request_id});
  assert.equal(readback.details.receipt.task_id, 'same-task');
  assert.equal(readback.details.receipt.request_id, frozen.request_id);
});

test('an evidence cut preserves the order and revisions of the original input after a lost reply', async () => {
  let frozen, posts = 0;
  const request = async (path, init) => {
    if (path.endsWith('/input')) return frozen ? {payload: frozen} : null;
    assert.match(path, /assistant_turn_id=original-turn/);
    const body = JSON.parse(init.body);
    if (frozen) assert.deepEqual(body, frozen);
    frozen = body;
    if (++posts === 1) throw new TypeError('response lost');
    return {task_id: 'evidence-task', request_id: body.request_id, delivery_intent: body.delivery_intent};
  };
  const cuts = ['second-camera', 'original-report'].map((id, index) => ({
    asset_id: id, expected_asset_updated_at: '2026-11-29T11:00:00.123456+00:00',
    segment_id: `segment-${index}`, segment_version: 2, start_ms: 50, end_ms: 1400,
    preserve_audio: Boolean(index), reason: '对应实际片段证据',
  }));
  const params = {name: '现场回顾', aspect_ratio: '9:16', cuts, duration_range_seconds: [2, 3],
    delivery_intent: 'pending_edits'};
  const first = setup(request).tools.create_evidence_source_task;
  await assert.rejects(first.execute('submit', {...params, duration_range_seconds: [1, 2.5]}), error => {
    assert.equal(error.businessFailure.submission_effect, 'not_submitted');
    assert.match(error.businessFailure.reason, /2.7 秒/);
    assert.match(error.businessFailure.repair_action, /缩短至少 200 毫秒/);
    return true;
  });
  assert.equal(posts, 0);
  await assert.rejects(first.execute('submit', params), BusinessResultUnknown);
  await assert.rejects(first.execute('reordered', {...params, cuts: [...cuts].reverse()}), /原参数/);
  const reopened = setup(request).tools.create_evidence_source_task;
  const changed = {...cuts[0], expected_asset_updated_at: '2026-11-29T11:00:00.123457Z'};
  await assert.rejects(reopened.execute('changed-revision', {...params, cuts: [changed, cuts[1]]}), /持久输入/);
  await assert.rejects(reopened.execute('changed-intent', {...params, delivery_intent: 'render_adopted'}), /持久输入/);
  assert.equal(posts, 1);
  const recovered = await reopened.execute('replay', params);
  assert.equal(recovered.details.receipt.task_id, 'evidence-task');
  assert.equal(recovered.details.receipt.delivery_intent, 'pending_edits');
  assert.match(recovered.details.instruction, /先执行已要求的修改/);
  assert.deepEqual(frozen.cuts, cuts);
});

test('overlong evidence can mark its own silent tail on the same request and replay the original proposal', async () => {
  const cuts = [
    {asset_id: 'main', expected_asset_updated_at: asset.updated_at, segment_id: 'spoken', segment_version: 2,
      start_ms: 0, end_ms: 8000, preserve_audio: true, reason: '保留完整介绍'},
    {asset_id: 'room', expected_asset_updated_at: asset.updated_at, segment_id: 'wide', segment_version: 3,
      start_ms: 500, end_ms: 8733, preserve_audio: false, reason: '场地总览'},
  ];
  const proposed = {name: '场地短片', aspect_ratio: '16:9', duration_range_seconds: [10, 16], cuts};
  let frozen, receipt, posts = 0, rejectedId;
  const request = async (path, init) => {
    if (path.endsWith('/input')) return frozen ? {payload: frozen} : null;
    if (!init) {
      assert.equal(path, `/api/source-tasks/${rejectedId}`);
      return receipt;
    }
    const body = JSON.parse(init.body);
    assert.equal(body.request_id, rejectedId);
    if (frozen) assert.deepEqual(body, frozen);
    frozen = body;
    receipt = {request_id: body.request_id, task_id: 'evidence-task', source_media: {
      duration_adjustment: {proposed_ms: 16233, adopted_ms: 16000, shortened_ms: 233},
    }};
    if (++posts === 1) throw new TypeError('lost response after commit');
    return receipt;
  };
  const {tools} = setup(request);
  await assert.rejects(tools.create_evidence_source_task.execute('proposal', proposed), error => {
    assert.equal(error.businessFailure.submission_effect, 'not_submitted');
    assert.match(error.businessFailure.repair_action, /缩短至少 233 毫秒.*minimum_end_ms/);
    rejectedId = error.businessFailure.request_id;
    return true;
  });
  await assert.rejects(tools.create_evidence_source_task.execute('spoken-tail', {...proposed,
    cuts: [{...cuts[0], minimum_end_ms: 7700}, cuts[1]],
  }), /只能用于静音镜头/);
  await assert.rejects(tools.create_evidence_source_task.execute('too-little', {...proposed,
    cuts: [cuts[0], {...cuts[1], minimum_end_ms: 8600}],
  }), error => error.businessFailure.submission_effect === 'not_submitted');
  assert.equal(posts, 0);
  const authorized = {...proposed, cuts: [cuts[0], {...cuts[1], minimum_end_ms: 8400}]};
  await assert.rejects(tools.create_evidence_source_task.execute('adequate', authorized), error =>
    error instanceof BusinessResultUnknown && error.businessFailure.request_id === rejectedId);
  assert.deepEqual(frozen, {...authorized, request_id: rejectedId});
  assert.deepEqual((await tools.read_source_task.execute('read')).details.receipt, receipt);
  const reopened = setup(request).tools.create_evidence_source_task;
  await assert.rejects(reopened.execute('changed-bound', {...authorized,
    cuts: [cuts[0], {...cuts[1], minimum_end_ms: 8300}],
  }), /持久输入/);
  assert.equal(posts, 1);
  const replay = await reopened.execute('replay', authorized);
  assert.deepEqual(replay.details.receipt, receipt);
  assert.equal(posts, 2);
});

test('candidate evidence reads each exact asset revision and returns a small diverse set', async () => {
  const make = (asset_id, segment_id, use_state = 'available') => ({
    details: {source: {media_type: 'video'}, match_tier: 'text'},
    authorization: {use_state}, readback: {asset_id, segment_id, version: asset.updated_at, segment_version: 2},
  });
  const paths = [];
  const {tools} = setup(async path => {
    if (path.startsWith('/api/creation-candidates/search')) return {
      schema: 'candidate-discovery/v1',
      domains: {material: {candidates: [
        make('report', 'first'), make('report', 'third'), make('camera', 'second'),
        make('reference-only', 'not-a-cut', 'reference_only'),
      ], truncated: false}},
    };
    const url = new URL(path, 'http://test');
    const assetId = url.pathname.split('/').at(-2);
    const segment = url.searchParams.get('segment_id');
    assert.equal(url.searchParams.get('expected_updated_at'), asset.updated_at);
    paths.push(assetId);
    return {asset_id: assetId, updated_at: asset.updated_at, file_name: `${assetId}.mp4`, audio_present: true,
      items: [{id: segment, segment_version: 2, start_seconds: 2, end_seconds: 4,
        description: '已登记的有界描述', corrected_transcript: '', visual: {summary: '', sample_times: []}}]};
  });
  const result = await tools.find_evidence_cuts.execute('lookup', {query: '活动'});
  assert.deepEqual(paths, ['report', 'camera', 'report']);
  assert.deepEqual(result.details.candidates.map(item => item.segment_id), ['first', 'second', 'third']);
  assert.equal(result.details.candidates[0].expected_asset_updated_at, asset.updated_at);
  assert.equal(result.details.candidates[0].description, '已登记的有界描述');
});

function homeTools(t, respond) {
  const environment = {AI_VIDEO_DIARY_AGENT_API_BASE: 'http://fixture.invalid',
    AI_VIDEO_DIARY_AGENT_TURN_ID: 'original-turn', AI_VIDEO_DIARY_AGENT_INPUT_ID: 'original-input'};
  t.mock.method(globalThis, 'fetch', (url, init) => respond(new URL(url), init, environment));
  const tools = {};
  createDiaryTools(environment).register({registerTool: tool => tools[tool.name] = tool});
  return tools;
}

test('home file search returns independently qualified, already-read cuts on a file miss', async t => {
  const filePage = {assets: [], total_count: 0, offset: 0, limit: 8, has_more: false};
  const make = (id, use_state = 'available', match_tier = 'partial') => ({
    details: {source: {media_type: 'video'}, match_tier},
    authorization: {status: 'needs_confirmation', use_state},
    readback: {asset_id: id, segment_id: `seg-${id}`, version: asset.updated_at, segment_version: 3},
  });
  const rows = [make('sound'), make('wide', 'not_for_publish'),
    make('restricted', 'not_for_automation'), make('duration-only', 'available', 'structural')];
  const queries = [], reads = [], writes = [];
  const tools = homeTools(t, (url, init) => {
    if (url.pathname === '/api/production/materials') return Response.json(filePage);
    if (url.pathname === '/api/creation-candidates/search') {
      queries.push(url.searchParams.get('q'));
      return Response.json({schema: 'candidate-discovery/v1', domains: {material: {status: 'matched',
        total_count: rows.length, candidates: rows, truncated: false, qualification_message: '按已保存的文字匹配。'}}});
    }
    if (url.pathname.endsWith('/evidence')) {
      const id = url.pathname.split('/').at(-2);
      assert.equal(url.searchParams.get('expected_updated_at'), asset.updated_at);
      assert.equal(url.searchParams.get('segment_id'), `seg-${id}`);
      reads.push(id);
      return Response.json({asset_id: id, updated_at: asset.updated_at, file_name: id, audio_present: id === 'sound',
        items: [{id: `seg-${id}`, segment_version: 3, start_seconds: 0, end_seconds: 3,
          description: `镜头 ${id}`, corrected_transcript: '', visual: {summary: '', sample_times: []}}]});
    }
    if (url.pathname.endsWith('/input')) return Response.json(null);
    assert.equal(url.pathname, '/api/source-tasks');
    assert.equal(init.method, 'POST');
    const body = JSON.parse(init.body);
    writes.push(body);
    return Response.json({task_id: 'saved-task', request_id: body.request_id});
  });
  const phrasings = ['技术开放日现场', '技术中心 现场演示 开放日'];
  let candidates;
  for (const query of phrasings) {
    const result = await tools.search_material_library.execute('browse', {query});
    const details = JSON.parse(result.content[0].text);
    assert.deepEqual(details.matches, []);
    assert.equal(details.total_count, 0);
    const found = details.segment_evidence;
    assert.equal(found.discovery_status, 'matched');
    assert.equal(found.qualification_message, '按已保存的文字匹配。');
    assert.equal(found.returned_count, 2);
    assert.deepEqual(found.candidates.map(cut => [cut.asset_id, cut.segment_version, cut.match_tier,
      cut.use_state, cut.authorization_status]), [
      ['sound', 3, 'partial', 'available', 'needs_confirmation'],
      ['wide', 3, 'partial', 'not_for_publish', 'needs_confirmation'],
    ]);
    candidates = found.candidates;
  }
  assert.deepEqual(queries, phrasings);
  assert.deepEqual(reads, ['sound', 'wide', 'sound', 'wide']);
  assert.equal(writes.length, 0);
  const receipt = await tools.create_evidence_source_task.execute('adopt', {name: '开放日', aspect_ratio: '16:9',
    duration_range_seconds: null, delivery_intent: 'save_only', cuts: [...candidates].reverse().map(cut => ({
      evidence_ref: cut.evidence_ref, preserve_audio: cut.audio_present, reason: cut.description,
    }))});
  assert.equal(receipt.details.receipt.task_id, 'saved-task');
  assert.deepEqual(writes[0].cuts.map(cut => [cut.asset_id, cut.segment_id, cut.segment_version,
    cut.expected_asset_updated_at, cut.start_ms, cut.end_ms, cut.preserve_audio]), [
    ['wide', 'seg-wide', 3, asset.updated_at, 0, 3000, false],
    ['sound', 'seg-sound', 3, asset.updated_at, 0, 3000, true],
  ]);
});

test('a file miss preserves empty, unavailable, failed and superseded evidence searches', async t => {
  const tools = homeTools(t, (url, _init, env) => {
    const query = url.searchParams.get('q');
    if (url.pathname === '/api/production/materials') {
      if (query === 'new input') env.AI_VIDEO_DIARY_AGENT_INPUT_ID = 'next-input';
      const offset = Number(url.searchParams.get('offset'));
      const assets = query === 'file' && !offset ? [{id: 'file', use_state: 'available', file_name: 'file.mp4'}] : [];
      return Response.json({assets, total_count: query === 'file' ? 1 : 0, offset, limit: 8, has_more: false});
    }
    assert.equal(url.pathname, '/api/creation-candidates/search');
    if (query === 'denied') return Response.json({detail: '读取权限不足'}, {status: 403});
    assert.ok(['empty', 'unknown'].includes(query));
    return Response.json({schema: 'candidate-discovery/v1', domains: {material: {status: query,
      reason: query === 'unknown' ? 'reference_unavailable_or_changed' : null,
      truncated: query === 'unknown' ? null : false, candidates: []}}});
  });
  for (const offset of [0, 8]) {
    const {details} = await tools.search_material_library.execute('file-page', {query: 'file', offset});
    assert.equal(details.total_count, 1);
    assert.equal(details.matches.length, offset === 0 ? 1 : 0);
    assert.ok(!('segment_evidence' in details));
  }
  for (const query of ['empty', 'unknown']) {
    const {details} = await tools.search_material_library.execute('search', {query});
    assert.equal(details.total_count, 0);
    assert.deepEqual(details.segment_evidence.candidates, []);
    assert.equal(details.segment_evidence.discovery_status, query);
    assert.equal(details.segment_evidence.returned_count, 0);
    assert.equal(details.segment_evidence.truncated, query === 'unknown' ? null : false);
  }
  const denied = await tools.search_material_library.execute('search', {query: 'denied'});
  assert.equal(denied.isError, true);
  assert.equal(denied.details.failure.error, 'http_403');
  const stale = await tools.search_material_library.execute('search', {query: 'new input'});
  assert.equal(stale.isError, true);
  assert.match(stale.details.failure.reason, /用户输入已变化/);
});

test('whole evidence references repair the observed 16.233s proposal without guessing seconds or editing original sound', async () => {
  const observed = [
    {assetId: 'spoken-asset', segmentId: 'spoken', start: 0, end: 12, audio: true, samples: [1.8, 6, 10.2]},
    {assetId: 'picture-asset', segmentId: 'wide', start: 12.2, end: 16.433, audio: false, samples: [12.835, 14.316, 15.798]},
  ];
  let frozen, posts = 0;
  const request = async (path, init) => {
    if (path.startsWith('/api/creation-candidates/search')) return {
      schema: 'candidate-discovery/v1', domains: {material: {candidates: observed.map(row => ({
        readback: {asset_id: row.assetId, version: asset.updated_at, segment_id: row.segmentId, segment_version: 1},
        authorization: {use_state: 'available'}, details: {source: {media_type: 'video'}, match_tier: 'text'},
      })), truncated: false}},
    };
    if (path.includes('/evidence')) {
      const row = observed.find(item => path.includes(item.assetId));
      return {asset_id: row.assetId, updated_at: asset.updated_at, audio_present: row.audio, file_name: row.assetId,
        items: [{id: row.segmentId, segment_version: 1, start_seconds: row.start, end_seconds: row.end,
          description: '已读片段', corrected_transcript: '', visual: {status: 'ready', summary: '', sample_times: row.samples}}]};
    }
    if (path.endsWith('/input'))
      return frozen && path.includes(frozen.request_id) ? {payload: frozen} : null;
    const payload = JSON.parse(init.body);
    if (frozen) assert.deepEqual(payload, frozen);
    frozen = payload;
    if (++posts === 1) throw new TypeError('response lost after receiving proposal');
    return {request_id: frozen.request_id, task_id: 'evidence-task'};
  };
  const {tools, source} = setup(request);
  const {details} = await tools.find_evidence_cuts.execute('find', {query: '活动回顾'});
  const [spoken, wide] = details.candidates;
  assert.deepEqual([[spoken.start_ms, spoken.end_ms], [wide.start_ms, wide.end_ms]], [[0, 12000], [12200, 16433]]);
  assert.deepEqual(wide.sample_times_ms, [12835, 14316, 15798]);
  assert.ok(!('source_end_seconds' in wide));
  const params = {name: '活动回顾', aspect_ratio: '9:16', duration_range_seconds: [10, 16],
    delivery_intent: 'render_adopted', cuts: [
      {evidence_ref: spoken.evidence_ref, preserve_audio: true, reason: '完整发言'},
      {evidence_ref: wide.evidence_ref, preserve_audio: false, reason: '场地画面'},
    ]};
  const wrongUnits = observed.map(row => ({asset_id: row.assetId, segment_id: row.segmentId, segment_version: 1,
    expected_asset_updated_at: asset.updated_at, start_ms: row.start, end_ms: row.end,
    preserve_audio: row.audio, reason: '错误填写秒数'}));
  await assert.rejects(tools.create_evidence_source_task.execute('wrong units', {...params, cuts: wrongUnits}),
    error => error.businessFailure.submission_effect === 'not_submitted' && /整数毫秒/.test(error.message));
  await assert.rejects(tools.create_evidence_source_task.execute('essential ending', {...params,
    cuts: [params.cuts[0], {...params.cuts[1], lock_end: true}],
  }), error => error.businessFailure.submission_effect === 'not_submitted' && /233 毫秒/.test(error.businessFailure.repair_action));
  assert.equal(posts, 0);
  await assert.rejects(tools.create_evidence_source_task.execute('create', params), BusinessResultUnknown);
  assert.deepEqual(frozen.cuts.map(({start_ms, end_ms, minimum_end_ms, preserve_audio}) => [
    start_ms, end_ms, minimum_end_ms, preserve_audio,
  ]), [[0, 12000, undefined, true], [12200, 16433, 15832, false]]);
  assert.deepEqual(frozen.cuts.map(cut => cut.asset_id), ['spoken-asset', 'picture-asset']);
  const reopened = setup(request).tools;
  await assert.rejects(reopened.create_evidence_source_task.execute('changed lock', {...params,
    cuts: [params.cuts[0], {...params.cuts[1], lock_end: true}],
  }), /持久输入/);
  const replay = await reopened.create_evidence_source_task.execute('recover', params);
  assert.equal(replay.details.receipt.task_id, 'evidence-task');
  source.inputId = 'next-human-input';
  await assert.rejects(tools.create_evidence_source_task.execute('stale ref', params), error =>
    error.businessFailure.submission_effect === 'not_submitted' && /本轮未回读/.test(error.message));
  assert.equal(posts, 2);
});

test('source task context keeps editor stage and projects the host execution route without inventing script or narration',async()=>{
  const paths=[];
  const requirements={task_kind:'source_video_edit',next_required_stage:'render',
    not_applicable_preparation_kinds:['narration','montage']};
  const workspace={task:{id:'source-task',stage:'montage',confirmed_script_id:null,
    current_timeline_version_id:'source-version',timeline_sequence:1,updated_at:'revision'},
    plan:{id:'source-plan',source_media:{asset_id:'video',asset_updated_at:asset.updated_at,
      source_start_seconds:0,source_end_seconds:9.234,aspect_ratio:'16:9',preserve_audio:true,
      file_signature:{size_bytes:'243094130',mtime_ns:'private-nanoseconds',inode:'private-inode'}}},
    montage:{clips:[],cues:[],audio_timeline:{tracks:[]}},scripts:[]};
  const context=createTaskContext({taskId:'source-task',selectedRefs:[],playheadMs:null,
    initialTaskRead:false,initialScriptDraftUpdatedAt:null,verifyTaskVersion:current=>assert.equal(current,workspace),
    request:async path=>{
      paths.push(path);
      if(path==='/api/creation-tasks/source-task')return workspace;
      assert.equal(path,'/api/creation-tasks/source-task/execution');
      return {task_id:'source-task',job:null,current_stage:null,task_execution:requirements};
    }});
  const facts=await context.readCurrentTaskFacts();
  assert.equal(facts.stage,'montage');
  assert.deepEqual(facts.execution.task_execution,requirements);
  assert.equal(facts.execution.job,null);assert.equal(facts.confirmed_script,null);
  assert.equal(facts.narration_segment_count,0);assert.equal(facts.script_context,undefined);
  const {file_signature,...source}=workspace.plan.source_media;
  assert.deepEqual(facts.plan.source_media,{...source,source_file_size_bytes:file_signature.size_bytes});
  assert.equal(paths.length,2);
});
