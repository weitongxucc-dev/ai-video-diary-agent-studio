import test from 'node:test';
import assert from 'node:assert/strict';
import {createBusinessRequest} from '../diary/transport.ts';
import {registerObservationTools} from '../diary/observation-tools.ts';

test('font reads use the observation tool and stay in the bound task', async () => {
  const tools = new Map();
  const calls = [];
  const request = createBusinessRequest({
    taskId: 'font-task', readCredentials: () => ({}), getSignal: () => undefined,
    fetchRequest: () => { throw new Error('must use the host'); },
    businessCall: async (operation, args) => {
      calls.push({operation, args});
      return {ok: true, value: {task_id: 'font-task'}};
    },
  });
  registerObservationTools({registerTool: tool => tools.set(tool.name, tool)}, {
    request, taskId: 'font-task',
  });
  const read = tools.get('read_task_observations').execute;
  await read('ordinary', {});
  await read('list-fonts', {font_query: 'installed', prefix: 'PingFang'});
  await read('read-mixed-text', {font_query: 'coverage', family: 'Helvetica', text: 'QA 中文 + Latin'});
  assert.deepEqual(calls, [
    {operation: 'read_task_observations', args: {task_id: 'font-task'}},
    {operation: 'read_task_observations', args: {task_id: 'font-task',
      font_query: {mode: 'installed', prefix: 'PingFang'}}},
    {operation: 'read_task_observations', args: {task_id: 'font-task',
      font_query: {mode: 'coverage', family: 'Helvetica', text: 'QA 中文 + Latin'}}},
  ]);
});
