import test from 'node:test';
import assert from 'node:assert/strict';
import {createBusinessRequest} from '../diary/transport.ts';
import {registerObservationTools} from '../diary/observation-tools.ts';

const object = 'clip:selected';
const selection = {
  before_job_id: 'original-before',
  after_job_id: 'original-after',
  object_ref: object,
  timeline_timestamp_seconds: 3.5,
};

function observations() {
  const item = (id, version, sequence, pixel_mean_rgb, output_role, stale) => ({
    job_id: id, status: 'succeeded', timeline_version_id: version, stale,
    result: {
      observation_id: id, task_id: 'task', timeline_version_id: version,
      timeline_sequence: sequence, measurement_scope: 'actual_output_bounded_frames', output_role,
      output: {artifact_id: `artifact-${id}`, producer_job_id: `producer-${id}`, sha256: (stale ? 'a' : 'b').repeat(64)},
      samples: [
        {object_refs: ['clip:other'], frame_timestamp_seconds: 1, width: 1280, height: 720,
          sha256: 'c'.repeat(64), pixel_mean_rgb: [255, 255, 255]},
        {object_refs: [object], timestamp_seconds: 3.49, frame_timestamp_seconds: stale ? 1 : 3.5,
          ...(stale ? {timeline_timestamp_seconds: 3.5} : {}),
          sha256: (stale ? 'd' : 'e').repeat(64), width: 1280, height: 720, pixel_mean_rgb},
      ],
    },
  });
  return {task_id: 'task', timeline_version_id: 'final-version', observations: [
    item('original-before', 'base-version', 1, [100, 90, 50], 'composed_preview', true),
    item('original-after', 'final-version', 2, [121, 88, 50], 'composed_output', false),
  ]};
}

function tool(page) {
  const calls = [];
  const tools = new Map();
  registerObservationTools({registerTool: item => tools.set(item.name, item)}, {
    taskId: 'task',
    request: async (...args) => { calls.push(args); return page; },
  });
  return {calls, read: tools.get('read_task_observations').execute};
}

test('reports aligned original observations with identities and an explicitly directed measurement', async () => {
  const page = observations();
  const {read, calls} = tool(page);
  const reply = await read('read-comparison', {comparison: selection});
  assert.deepEqual(calls, [['/api/creation-tasks/task/observations?observation_job_id=original-before&observation_job_id=original-after']]);
  const report = JSON.parse(reply.content[0].text);
  assert.deepEqual(reply.details.observations, page.observations);
  assert.equal(report.status, 'compared');
  assert.equal(report.object_ref, object);
  assert.equal(report.timeline_timestamp_seconds, 3.5);
  assert.deepEqual([report.sample_a.timeline_version_id, report.sample_b.timeline_version_id], ['base-version', 'final-version']);
  assert.deepEqual([report.sample_a.output_sha256, report.sample_b.output_sha256], ['a'.repeat(64), 'b'.repeat(64)]);
  assert.equal(report.sample_a.output_frame_timestamp_seconds, 1);
  assert.equal(report.sample_b.output_frame_timestamp_seconds, 3.5);
  assert.deepEqual([report.sample_a.output_role, report.sample_b.output_role], ['composed_preview', 'composed_output']);
  assert.deepEqual(report.measurement, {
    kind: 'whole_frame_rgb_channel_means', relationship: 'later_version_minus_earlier_version', delta_rgb: [21, -2, 0],
  });
  assert.match(report.report, /本轮助手只收到文字测量回执，没有收到采样画面。/u);
  assert.deepEqual(report.limits.not_checked, ['ocr', 'visual_semantics', 'speech_and_listening']);
});

test('uses chronological version order and includes both decoded frame identities in the report', async () => {
  const {read} = tool(observations());
  const reply = await read('swapped', {
    comparison: {...selection, before_job_id: selection.after_job_id, after_job_id: selection.before_job_id},
  });
  const report = reply.details.comparison;
  assert.equal(report.version_relationship, 'ordered_versions');
  assert.deepEqual([report.sample_a.job_id, report.sample_b.job_id], [selection.before_job_id, selection.after_job_id]);
  assert.deepEqual(report.measurement.delta_rgb, [21, -2, 0]);
  assert.match(report.report, /较早版本：预览 V1/u);
  assert.match(report.report, /较晚版本：成片 V2/u);
  assert.match(report.report, new RegExp(`实际解码位置 1 秒，采样帧 SHA-256 ${'d'.repeat(64)}`));
  assert.match(report.report, new RegExp(`实际解码位置 3.5 秒，采样帧 SHA-256 ${'e'.repeat(64)}`));
});

test('compares independent artifacts of the same version as two samples', async () => {
  const page = observations();
  const [first, second] = page.observations;
  second.timeline_version_id = second.result.timeline_version_id = first.timeline_version_id;
  second.result.timeline_sequence = first.result.timeline_sequence;
  const {read} = tool(page);
  const report = (await read('same-version', {comparison: selection})).details.comparison;
  assert.equal(report.version_relationship, 'same_version');
  assert.equal(report.measurement.relationship, 'sample_b_minus_sample_a');
  assert.match(report.report, /样本 A：预览 V1/u);
  assert.match(report.report, /样本 B：成片 V1/u);
  assert.doesNotMatch(report.report, /修改[前后]|较[早晚]版本/u);
});

test('dispatches the specified observation IDs through the Pi business transport', async () => {
  const calls = [];
  const tools = new Map();
  const request = createBusinessRequest({
    taskId: 'task', getToolCallId: () => 'comparison', getSignal: () => undefined,
    readActionSource: () => ({}),
    businessCall: async (operation, args) => { calls.push({operation, args}); return {ok: true, value: observations()}; },
  });
  registerObservationTools({registerTool: item => tools.set(item.name, item)}, {taskId: 'task', request});
  const result = await tools.get('read_task_observations').execute('comparison', {comparison: selection});
  assert.equal(result.details.comparison.status, 'compared');
  assert.deepEqual(calls, [{
    operation: 'read_task_observations', args: {task_id: 'task', observation_job_ids: ['original-before', 'original-after']},
  }]);
});

test('continues a bounded source page through the same read-only Pi operation', async () => {
  const calls = [];
  const tools = new Map();
  const page = {kind: 'observation_source_targets', task_id: 'task', targets: [], next_source_after: null};
  const request = createBusinessRequest({
    taskId: 'task', getToolCallId: () => 'source-page', getSignal: () => undefined,
    readActionSource: () => ({}),
    businessCall: async (operation, args) => { calls.push({operation, args}); return {ok: true, value: page}; },
  });
  registerObservationTools({registerTool: item => tools.set(item.name, item)}, {taskId: 'task', request});
  const read = tools.get('read_task_observations').execute;
  assert.deepEqual((await read('source-page', {source_after: 'artifact-original'})).details, page);
  await assert.rejects(read('mixed-query', {source_after: 'artifact-original', comparison: selection}));
  assert.deepEqual(calls, [{
    operation: 'read_task_observations', args: {task_id: 'task', source_after: 'artifact-original'},
  }]);
});

test('cannot substitute current stale, unrelated, unfinished, or nonaligned receipts', async () => {
  for (const invalidate of [
    after => { after.stale = true; },
    after => { after.status = 'queued'; },
    after => { after.result.task_id = 'another-task'; },
    after => { after.result.observation_id = 'another-job'; },
    after => { after.result.output.sha256 = 'wrong'; },
    after => { after.result.output.artifact_id = 'artifact-original-before'; },
    after => { after.result.timeline_sequence = 1; },
    after => { after.result.samples[1].object_refs = ['clip:other']; },
    after => { after.result.samples[1].frame_timestamp_seconds = 3.533333; },
    after => { after.result.samples[1].frame_timestamp_seconds = null; },
    after => { after.result.samples[1].width = 640; },
  ]) {
    const page = observations();
    invalidate(page.observations[1]);
    const {read} = tool(page);
    const report = JSON.parse((await read('read-comparison', {comparison: selection})).content[0].text);
    assert.equal(report.status, 'unavailable');
    assert.equal(report.measurement, undefined);
  }
  const {read, calls} = tool(observations());
  await assert.rejects(read('mixed-query', {comparison: selection, font_query: 'installed'}));
  assert.equal(calls.length, 0);
});
