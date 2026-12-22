import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
const api = vi.hoisted(() => ({ status: vi.fn(), prepare: vi.fn(), read: vi.fn(), finalize: vi.fn(), preview: vi.fn() }));
vi.mock('@/lib/api/device-preparation', () => ({
  getDeviceResourceStatus: api.status, prepareCpuResources: api.prepare,
  getDevicePreparation: api.read, finalizeDevicePreparation: api.finalize,
}));
vi.mock('@/lib/api/creation-tasks', () => ({ previewCreationExecution: api.preview }));
import { DeviceResourcePreparationPanel } from '../DeviceResourcePreparationPanel';
import { ApiRequestError } from '@/lib/api/transport';
import { LOCAL_MEMBER_TOKEN_STORAGE_KEY, storeLocalMemberToken } from '@/lib/local-member-auth';

const scope = 'a'.repeat(64), otherScope = 'b'.repeat(64);
const key = (owner = scope) => `yaohe:cpu-preparation:v1:${owner}`;
const uuid = '23a3fb3d-8ca3-462e-973b-e92bd4de99b1';
const payload = { request_id: uuid, kind: 'cpu', shape: { width_px: 1080, height_px: 1920,
  frame_rate: 30, duration_seconds: 17, clip_count: 6, audio_input_count: 2, sample_rate: 48000, channels: 2 } };
const status = { platform: 'darwin', cpu_preparation_supported: true, preparation_configured: true,
  actor_scope: scope, profile_status: 'unprepared', revision: null, available_operations: [] };
const queued = { id: 'original-work', plan_id: 'original-plan', state: 'waiting', wait_reason: null };
const done = { ...queued, state: 'done' };
const cutId = 'a4'.repeat(16);
const cutPayload = { ...payload, shape: { ...payload.shape, measure_mp4_cut: true } };
const cutQueued = { ...queued, id: cutId, mp4_cut_measurement: 'unknown' };
const sourceBytes = 260_204_973;
const verifiedPreview = (taskId: string, bytes = sourceBytes) => ({ task_id: taskId,
  source_audio_input: { status: 'verified', source_bytes: bytes, input_count: 1, max_input_count: 2, max_input_bytes: 46_913_536 } });
const timelinePreview = (taskId = 'task-a', version = 'saved-v28', duration = 120) => ({
  task_id: taskId,
  render_specification: { width_px: 1920, height_px: 1080, profile: { status: 'unknown' },
    timeline_input: { timeline_version_id: version, clip_count: 21, overlay_count: 1, duration_seconds: duration } },
  source_audio_input: { ...verifiedPreview(taskId).source_audio_input, source_duration_seconds: 120.033 },
});
const requestSignal = expect.any(AbortSignal);
const newerAttempt = { scope, payload: { ...payload, request_id: 'd5f4c852-b615-485e-91f4-005ac9b74e23' } };

beforeEach(() => {
  vi.resetAllMocks(); localStorage.clear();
  vi.spyOn(crypto, 'randomUUID').mockReturnValue(uuid);
  api.status.mockResolvedValue(status);
  api.prepare.mockResolvedValue(queued);
  api.read.mockResolvedValue(queued);
});

it('recognizes CPU picture and audio preparation without requiring an unrelated short preview profile', async () => {
  api.status.mockResolvedValue({ ...status, profile_status: 'available', available_operations: ['cpu_render', 'cpu_audio'] });
  render(<DeviceResourcePreparationPanel />);
  expect(await screen.findByText('基础媒体准备已记录')).toBeVisible();
});

it('shows the actual unsupported platform and never submits preparation', async () => {
  api.status.mockResolvedValue({ ...status, platform: 'win32', cpu_preparation_supported: false });
  render(<DeviceResourcePreparationPanel/>);
  expect(await screen.findByText(/当前系统尚不支持基础媒体准备/)).toBeVisible();
  expect(screen.getByRole('button', { name: '开始准备基础媒体' })).toBeDisabled();
  expect(api.prepare).not.toHaveBeenCalled();
});

it('requires a configured desktop and keeps server status authoritative over saved finalization', async () => {
  localStorage.setItem(key(), JSON.stringify({ scope, payload, workId: queued.id, finalized: true }));
  api.status.mockResolvedValue({ ...status, preparation_configured: false });
  api.read.mockResolvedValue(done);
  render(<DeviceResourcePreparationPanel/>);
  expect(await screen.findByText(/请从桌面应用打开设置/)).toBeVisible();
  expect(screen.getByText('基础媒体尚未准备')).toBeVisible();
  expect(screen.queryByText('基础媒体准备已记录')).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: '重新准备基础媒体' })).toBeDisabled();
});

it('persists the complete input before POST and retries an unknown result with exactly the same UUID and shape', async () => {
  let persistedBeforePost: unknown;
  api.prepare.mockImplementationOnce(async () => {
    persistedBeforePost = JSON.parse(localStorage.getItem(key())!);
    throw new Error('连接中断，提交结果未知');
  }).mockResolvedValueOnce(queued);
  render(<DeviceResourcePreparationPanel/>);
  await screen.findByText('基础媒体尚未准备');
  expect(screen.getByRole('checkbox', { name: '同时测量 MP4 截取' })).not.toBeChecked();
  fireEvent.change(screen.getByRole('spinbutton', { name: '处理时长（秒）' }), { target: { value: '17' } });
  fireEvent.click(screen.getByRole('button', { name: '开始准备基础媒体' }));
  await screen.findByRole('alert');
  expect(persistedBeforePost).toMatchObject({ scope, payload, submittedAt: expect.any(String) });
  expect(screen.getByRole('spinbutton', { name: '处理时长（秒）' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: '继续这次准备' }));
  await screen.findByText('已排队，等待设备');
  expect(api.prepare).toHaveBeenNthCalledWith(1, payload, scope, requestSignal);
  expect(api.prepare).toHaveBeenNthCalledWith(2, payload, scope, requestSignal);
  expect(crypto.randomUUID).toHaveBeenCalledTimes(1);
});

it.each([
  { label: 'late success with a newer request', replacement: newerAttempt, rejected: false },
  { label: 'late success after clearing', replacement: null, rejected: false },
  { label: 'late input rejection with a newer request', replacement: newerAttempt, rejected: true },
])('preserves what another window stored on $label', async ({ replacement, rejected }) => {
  localStorage.setItem(key(), JSON.stringify({ scope, payload }));
  let settle!: () => void;
  api.prepare.mockImplementationOnce(() => new Promise((resolve, reject) => {
    settle = () => rejected ? reject(new ApiRequestError(422, '规格未接受')) : resolve(queued);
  }));
  render(<DeviceResourcePreparationPanel/>);
  fireEvent.click(await screen.findByRole('button', { name: '继续这次准备' }));
  await waitFor(() => expect(api.prepare).toHaveBeenCalledExactlyOnceWith(payload, scope, requestSignal));

  const replacementValue = replacement ? JSON.stringify(replacement) : null;
  if (replacementValue === null) localStorage.removeItem(key());
  else localStorage.setItem(key(), replacementValue);
  await act(async () => settle());

  expect(await screen.findByRole('alert')).toHaveTextContent('另一窗口已更新准备记录');
  expect(localStorage.getItem(key())).toBe(replacementValue);
  expect(screen.queryByText('已排队，等待设备')).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '调整准备设置' })).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: replacement ? '继续这次准备' : '开始准备基础媒体' })).toBeEnabled();
  expect(api.prepare).toHaveBeenCalledTimes(1);
});

it('does not write late finalization over the newer open preparation', async () => {
  localStorage.setItem(key(), JSON.stringify({ scope, payload, workId: queued.id }));
  api.read.mockResolvedValue(done);
  let finish!: () => void;
  api.finalize.mockImplementationOnce(() => new Promise(resolve => {
    finish = () => resolve({ ...done, profile_published: true, normal_work_started: false });
  }));
  render(<DeviceResourcePreparationPanel/>);
  fireEvent.click(await screen.findByRole('button', { name: '核验并启用' }));
  await waitFor(() => expect(api.finalize).toHaveBeenCalledExactlyOnceWith(queued.id, scope, requestSignal));
  const replacement = JSON.stringify(newerAttempt);
  localStorage.setItem(key(), replacement);
  await act(async () => finish());

  expect(await screen.findByRole('alert')).toHaveTextContent('另一窗口已更新准备记录');
  expect(localStorage.getItem(key())).toBe(replacement);
  expect(screen.queryByText(/设备准备已启用/)).not.toBeInTheDocument();
  expect(api.prepare).not.toHaveBeenCalled();
});

it('does not clear a newer preparation when the old correction checks device status', async () => {
  localStorage.setItem(key(), JSON.stringify({ scope, payload, inputRejected: true }));
  let finish!: () => void;
  api.status.mockResolvedValueOnce(status).mockImplementationOnce(() => new Promise(resolve => {
    finish = () => resolve(status);
  }));
  render(<DeviceResourcePreparationPanel/>);
  fireEvent.click(await screen.findByRole('button', { name: '调整准备设置' }));
  await waitFor(() => expect(api.status).toHaveBeenCalledTimes(2));
  const replacement = JSON.stringify(newerAttempt);
  localStorage.setItem(key(), replacement);
  await act(async () => finish());

  expect(await screen.findByRole('alert')).toHaveTextContent('另一窗口已更新准备记录');
  expect(localStorage.getItem(key())).toBe(replacement);
  expect(screen.getByRole('button', { name: '继续这次准备' })).toBeEnabled();
  expect(api.prepare).not.toHaveBeenCalled();
});

it('prefills verified picture layers and rechecks the current version before starting preparation', async () => {
  const preview = (version: string, layers: number) => ({ task_id: 'task-a',
    picture_preparation: { timeline_version_id: version, overlay_count: layers } });
  api.preview.mockResolvedValueOnce(preview('version-a', 2)).mockResolvedValue(preview('version-b', 3));
  render(<DeviceResourcePreparationPanel sourceTaskId="task-a"/>);
  await screen.findByText('本作品需要准备 2 层图文与字幕。');
  expect(screen.queryByText(/暂未核实本作品的原声输入大小/)).not.toBeInTheDocument();
  const count = screen.getByRole('spinbutton', { name: '图文与字幕总层数' });
  expect(count).toHaveValue(2);
  const start = screen.getByRole('button', { name: '开始准备基础媒体' });
  fireEvent.click(start);
  await screen.findByRole('alert');
  expect(count).toHaveValue(3);
  expect(api.prepare).not.toHaveBeenCalled();
  fireEvent.change(count, { target: { value: '2' } });
  fireEvent.click(start);
  await screen.findByText(/本作品至少需要 3 层图文与字幕/);
  expect(api.prepare).not.toHaveBeenCalled();
  fireEvent.change(count, { target: { value: '3' } });
  fireEvent.click(start);
  await screen.findByText('已排队，等待设备');
  expect(api.prepare).toHaveBeenCalledExactlyOnceWith({ ...payload,
    shape: { ...payload.shape, duration_seconds: 30, overlay_count: 3 } }, scope, requestSignal);
  expect(count).toHaveValue(3);
});

it('uses the current work layer count after reloading a finalized preparation', async () => {
  localStorage.setItem(key(), JSON.stringify({ scope, payload, workId: queued.id, finalized: true }));
  api.read.mockResolvedValue(done);
  api.preview.mockResolvedValue({ task_id: 'task-a', picture_preparation: { timeline_version_id: 'version-a', overlay_count: 2 } });
  render(<DeviceResourcePreparationPanel sourceTaskId="task-a"/>);
  await screen.findByText('本作品需要准备 2 层图文与字幕。');
  expect(screen.getByRole('spinbutton', { name: '图文与字幕总层数' })).toHaveValue(2);
  expect(api.prepare).not.toHaveBeenCalled();

  const nextId = '3df004ea-d5c9-4ef8-ab73-c1c5e0507eb3';
  vi.mocked(crypto.randomUUID).mockReturnValueOnce(nextId);
  fireEvent.click(screen.getByRole('button', { name: '重新准备基础媒体' }));
  await screen.findByText('已排队，等待设备');
  expect(api.prepare).toHaveBeenCalledExactlyOnceWith({ ...payload, request_id: nextId,
    shape: { ...payload.shape, overlay_count: 2 } }, scope, requestSignal);
});

it('does not apply layer edits from one work to another work', async () => {
  api.preview.mockImplementation(async (taskId: string) => ({ task_id: taskId, picture_preparation: {
    timeline_version_id: taskId, overlay_count: taskId === 'task-a' ? 2 : 3,
  } }));
  const view = render(<DeviceResourcePreparationPanel sourceTaskId="task-a"/>);
  await screen.findByText('本作品需要准备 2 层图文与字幕。');
  const layers = screen.getByRole('spinbutton', { name: '图文与字幕总层数' });
  const templates = screen.getByRole('spinbutton', { name: '动画模板层数' });
  fireEvent.change(layers, { target: { value: '5' } });
  fireEvent.change(templates, { target: { value: '4' } });
  expect(layers).toHaveValue(5);
  fireEvent.click(screen.getByRole('button', { name: '重新读取状态' }));
  await screen.findByText('本作品需要准备 2 层图文与字幕。');
  expect(layers).toHaveValue(5);
  expect(templates).toHaveValue(4);

  view.rerender(<DeviceResourcePreparationPanel sourceTaskId="task-b"/>);
  await screen.findByText('本作品需要准备 3 层图文与字幕。');
  expect(layers).toHaveValue(3);
  expect(templates).toHaveValue(0);
  expect(api.prepare).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: '开始准备基础媒体' }));
  await screen.findByText('已排队，等待设备');
  expect(api.prepare).toHaveBeenCalledExactlyOnceWith({ ...payload,
    shape: { ...payload.shape, duration_seconds: 30, overlay_count: 3 } }, scope, requestSignal);
});

it.each(['same work', 'another work', 'unknown origin'])('restores rejected layer edits after a reload only for the originating work (%s)', async target => {
  api.preview.mockImplementation(async (taskId: string) => ({ task_id: taskId, picture_preparation: {
    timeline_version_id: taskId, overlay_count: taskId === 'task-a' ? 2 : 3,
  } }));
  api.prepare.mockRejectedValueOnce(new ApiRequestError(422, '受控的明确拒绝'));
  const original = render(<DeviceResourcePreparationPanel sourceTaskId="task-a"/>);
  await screen.findByText('本作品需要准备 2 层图文与字幕。');
  fireEvent.change(screen.getByRole('spinbutton', { name: '图文与字幕总层数' }), { target: { value: '5' } });
  fireEvent.change(screen.getByRole('spinbutton', { name: '动画模板层数' }), { target: { value: '4' } });
  fireEvent.click(screen.getByRole('button', { name: '开始准备基础媒体' }));
  await screen.findByRole('button', { name: '调整准备设置' });
  original.unmount();
  if (target === 'unknown origin') {
    const oldAttempt = JSON.parse(localStorage.getItem(key())!);
    delete oldAttempt.sourceTaskId;
    localStorage.setItem(key(), JSON.stringify(oldAttempt));
  }

  const sameWork = target === 'same work';
  const otherWork = target === 'another work';
  render(<DeviceResourcePreparationPanel sourceTaskId={otherWork ? 'task-b' : 'task-a'}/>);
  const correct = await screen.findByRole('button', { name: '调整准备设置' });
  expect(screen.getByRole('spinbutton', { name: '图文与字幕总层数' })).toHaveValue(5);
  fireEvent.click(correct);
  await screen.findByText(`本作品需要准备 ${otherWork ? 3 : 2} 层图文与字幕。`);
  expect(screen.getByRole('spinbutton', { name: '图文与字幕总层数' })).toHaveValue(sameWork ? 5 : otherWork ? 3 : 2);
  expect(screen.getByRole('spinbutton', { name: '动画模板层数' })).toHaveValue(sameWork ? 4 : 0);
  expect(api.prepare).toHaveBeenCalledTimes(1);
});

it('keeps a reported but unknown original audio input visible beside the verified picture layers', async () => {
  api.preview.mockResolvedValue({ task_id: 'task-a', source_audio_input: { status: 'unknown' },
    picture_preparation: { timeline_version_id: 'version-a', overlay_count: 2 } });
  render(<DeviceResourcePreparationPanel sourceTaskId="task-a"/>);
  expect(await screen.findByText('本作品需要准备 2 层图文与字幕。')).toBeVisible();
  expect(screen.getByText(/暂未核实本作品的原声输入大小/)).toBeVisible();
});

it.each(['unavailable', 'missing version', 'missing layer count', 'missing requirement'])(
  'reports an unverified picture requirement as a read problem before submission (%s)', async failure => {
    const preview = { task_id: 'task-a', picture_preparation: { timeline_version_id: 'version-a', overlay_count: 2 } };
    api.preview.mockResolvedValueOnce(preview);
    if (failure === 'unavailable') {
      api.preview.mockRejectedValueOnce(new ApiRequestError(503, 'private fixture error'));
    } else {
      const requirement = failure === 'missing version' ? { overlay_count: 2 }
        : failure === 'missing layer count' ? { timeline_version_id: 'version-a' } : undefined;
      api.preview.mockResolvedValueOnce({ task_id: 'task-a', picture_preparation: requirement });
    }
    api.preview.mockResolvedValue(preview);
    render(<DeviceResourcePreparationPanel sourceTaskId="task-a"/>);
    await screen.findByText('本作品需要准备 2 层图文与字幕。');
    fireEvent.click(screen.getByRole('button', { name: '开始准备基础媒体' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('暂时无法核对本作品的准备要求，本次准备尚未开始。');
    expect(screen.queryByText(/有变化|private fixture error/)).not.toBeInTheDocument();
    expect(localStorage.getItem(key())).toBeNull();
    expect(api.prepare).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: '重新读取状态' }));
    await screen.findByText('本作品需要准备 2 层图文与字幕。');
    fireEvent.click(screen.getByRole('button', { name: '开始准备基础媒体' }));
    await screen.findByText('已排队，等待设备');
    expect(api.prepare).toHaveBeenCalledExactlyOnceWith({ ...payload,
      shape: { ...payload.shape, duration_seconds: 30, overlay_count: 2 } }, scope, requestSignal);
  });

it('rechecks original audio count even when the byte total stays unchanged', async () => {
  const preview = (count: number) => ({ task_id: 'task-a',
    source_audio_input: { status: 'unknown', source_bytes: sourceBytes, input_count: count } });
  api.preview.mockResolvedValueOnce(preview(3)).mockResolvedValue(preview(4));
  render(<DeviceResourcePreparationPanel sourceTaskId="task-a"/>);
  await screen.findByText(/共 3 路/);
  const count = screen.getByRole('spinbutton', { name: '同时使用的声音' });
  expect(count).toHaveValue(2);
  const start = screen.getByRole('button', { name: '开始准备基础媒体' });
  fireEvent.click(start);
  await screen.findByText(/本作品的原声输入已变化/);
  expect(api.prepare).not.toHaveBeenCalled();
  expect(count).toHaveValue(2);
  fireEvent.change(count, { target: { value: '1' } });
  fireEvent.click(start);
  await screen.findByText(/本作品至少需要 2 路原声/);
  expect(api.prepare).not.toHaveBeenCalled();
  fireEvent.change(count, { target: { value: '2' } });
  fireEvent.click(start);
  await screen.findByText('已排队，等待设备');
  expect(api.prepare).toHaveBeenCalledExactlyOnceWith({ ...payload,
    shape: { ...payload.shape, duration_seconds: 30, source_bytes: sourceBytes, audio_input_count: 2 } }, scope, requestSignal);
});

it.each(['missing', 'unsupported'])('keeps generic settings distinct from known work specifications when the canvas is %s', async kind => {
  const renderSpec = kind === 'unsupported' ? { width_px: 2048, height_px: 1080, profile: { status: 'unknown' } } : undefined;
  api.preview.mockResolvedValue({ task_id: 'task-a', render_specification: renderSpec });
  render(<DeviceResourcePreparationPanel sourceTaskId="task-a"/>);
  expect(await screen.findByText(/未核实剪辑规格.*通用设置/)).toBeVisible();
  expect(screen.getByRole('combobox', { name: '画面比例' })).toHaveTextContent('竖屏 9:16');
  expect(screen.getByRole('spinbutton', { name: '镜头数量' })).toHaveValue(6);
  if (kind === 'unsupported') {
    expect(screen.getByText(/2048 × 1080 像素.*没有这个尺寸/)).toBeVisible();
  }
});

it('applies the exact saved canvas, 21 clips, one subtitle layer and the longer audio duration', async () => {
  api.preview.mockResolvedValue(timelinePreview());
  render(<DeviceResourcePreparationPanel sourceTaskId="task-a"/>);
  expect(await screen.findByText(/当前剪辑 120 秒、21 个镜头、1 层图文与字幕/)).toBeVisible();
  expect(screen.getByRole('combobox', { name: '画面比例' })).toHaveTextContent('横屏 16:9');
  expect(screen.getByRole('combobox', { name: '分辨率' })).toHaveTextContent('1080p 成片');
  expect(screen.getByRole('spinbutton', { name: '处理时长（秒）' })).toHaveValue(120.033);
  expect(screen.getByRole('spinbutton', { name: '镜头数量' })).toHaveValue(21);
  expect(screen.getByRole('spinbutton', { name: '图文与字幕总层数' })).toHaveValue(1);
  fireEvent.click(screen.getByRole('button', { name: '开始准备基础媒体' }));
  await screen.findByText('已排队，等待设备');
  expect(api.prepare).toHaveBeenCalledExactlyOnceWith({ ...payload,
    shape: { ...payload.shape, width_px: 1920, height_px: 1080,
      duration_seconds: 120.033, clip_count: 21, overlay_count: 1, source_bytes: sourceBytes } }, scope, requestSignal);
});

it('lets a long work use a smaller manually chosen clip count for preparation', async () => {
  const preview = timelinePreview();
  preview.render_specification.timeline_input.clip_count = 84;
  api.preview.mockResolvedValue(preview);
  render(<DeviceResourcePreparationPanel sourceTaskId="task-a"/>);
  await screen.findByText(/84 个镜头、1 层图文与字幕/);
  const clips = screen.getByRole('spinbutton', { name: '镜头数量' });
  expect(clips).toHaveValue(84);
  fireEvent.change(clips, { target: { value: '12' } });
  expect(clips).toBeValid();
  fireEvent.click(screen.getByRole('button', { name: '开始准备基础媒体' }));
  await screen.findByText('已排队，等待设备');
  expect(api.prepare).toHaveBeenCalledExactlyOnceWith({ ...payload,
    shape: { ...payload.shape, width_px: 1920, height_px: 1080, duration_seconds: 120.033,
      clip_count: 12, overlay_count: 1, source_bytes: sourceBytes } }, scope, requestSignal);
});

it('rechecks version and canvas while preserving larger edits for the same work', async () => {
  const changed = timelinePreview('task-a', 'saved-v29', 130);
  changed.render_specification.width_px = 1280;
  changed.render_specification.height_px = 720;
  api.preview.mockResolvedValueOnce(timelinePreview()).mockResolvedValue(changed);
  render(<DeviceResourcePreparationPanel sourceTaskId="task-a"/>);
  await screen.findByText(/当前剪辑 120 秒/);
  const clips = screen.getByRole('spinbutton', { name: '镜头数量' });
  fireEvent.change(clips, { target: { value: '25' } });
  fireEvent.click(screen.getByRole('button', { name: '开始准备基础媒体' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('作品版本或制作规格已变化');
  expect(api.prepare).not.toHaveBeenCalled();
  expect(localStorage.getItem(key())).toBeNull();
  expect(screen.getByRole('combobox', { name: '分辨率' })).toHaveTextContent('720p 预览');
  expect(clips).toHaveValue(25);
  expect(screen.getByRole('spinbutton', { name: '处理时长（秒）' })).toHaveValue(130);
  fireEvent.click(screen.getByRole('button', { name: '开始准备基础媒体' }));
  await screen.findByText('已排队，等待设备');
  expect(api.prepare).toHaveBeenCalledExactlyOnceWith({ ...payload,
    shape: { ...payload.shape, width_px: 1280, height_px: 720, duration_seconds: 130,
      clip_count: 25, overlay_count: 1, source_bytes: sourceBytes } }, scope, requestSignal);
});

it('does not carry work-specific edits across a work switch', async () => {
  const next = timelinePreview('task-b', 'saved-b', 45);
  next.render_specification.timeline_input.clip_count = 8;
  api.preview.mockResolvedValueOnce(timelinePreview()).mockResolvedValue(next);
  const view = render(<DeviceResourcePreparationPanel sourceTaskId="task-a"/>);
  await screen.findByText(/当前剪辑 120 秒/);
  fireEvent.change(screen.getByRole('spinbutton', { name: '镜头数量' }), { target: { value: '25' } });
  fireEvent.change(screen.getByRole('spinbutton', { name: '处理时长（秒）' }), { target: { value: '150' } });
  view.rerender(<DeviceResourcePreparationPanel sourceTaskId="task-b"/>);
  await screen.findByText(/当前剪辑 45 秒、8 个镜头/);
  expect(screen.getByRole('spinbutton', { name: '镜头数量' })).toHaveValue(8);
  expect(screen.getByRole('spinbutton', { name: '处理时长（秒）' })).toHaveValue(120.033);
  expect(api.prepare).not.toHaveBeenCalled();
});

it.each([
  { typed: null, expected: 120.033 },
  { typed: '120', expected: 120.033 },
  { typed: '145.25', expected: 145.25 },
])('prepares at least the full original source duration and preserves larger values ($typed)', async ({ typed, expected }) => {
  const preview = verifiedPreview('task-a');
  api.preview.mockResolvedValue({ ...preview, source_audio_input: { ...preview.source_audio_input, source_duration_seconds: 120.033 } });
  api.prepare.mockRejectedValueOnce(new Error('lost response')).mockResolvedValueOnce(queued);
  render(<DeviceResourcePreparationPanel sourceTaskId="task-a"/>);
  await screen.findByText(/最长原声原片 120\.033 秒/);
  const duration = screen.getByRole('spinbutton', { name: '处理时长（秒）' });
  expect(duration).toHaveValue(120.033);
  if (typed !== null) {
    fireEvent.change(duration, { target: { value: typed } });
    fireEvent.blur(duration);
    expect(duration).toHaveValue(expected);
  }
  fireEvent.click(screen.getByRole('button', { name: '开始准备基础媒体' }));
  await screen.findByRole('alert');
  const submitted = { ...payload, shape: { ...payload.shape, duration_seconds: expected, source_bytes: sourceBytes } };
  expect(api.prepare).toHaveBeenCalledExactlyOnceWith(submitted, scope, requestSignal);
  expect(duration).toHaveValue(expected);

  fireEvent.click(screen.getByRole('button', { name: '继续这次准备' }));
  await screen.findByText('已排队，等待设备');
  expect(api.prepare).toHaveBeenNthCalledWith(2, submitted, scope, requestSignal);
  expect(api.preview).toHaveBeenCalledTimes(2);
});

it('requires fresh confirmation when source duration changes before preparation even with unchanged bytes and track count', async () => {
  const preview = verifiedPreview('task-a');
  const withDuration = (seconds: number) => ({ ...preview,
    source_audio_input: { ...preview.source_audio_input, source_duration_seconds: seconds } });
  api.preview.mockResolvedValueOnce(withDuration(120.033)).mockResolvedValue(withDuration(128.125));
  render(<DeviceResourcePreparationPanel sourceTaskId="task-a"/>);
  await screen.findByText(/最长原声原片 120\.033 秒/);
  fireEvent.click(screen.getByRole('button', { name: '开始准备基础媒体' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('本作品的原声输入已变化');
  expect(api.prepare).not.toHaveBeenCalled();
  expect(localStorage.getItem(key())).toBeNull();
  expect(screen.getByRole('spinbutton', { name: '处理时长（秒）' })).toHaveValue(128.125);
  fireEvent.click(screen.getByRole('button', { name: '开始准备基础媒体' }));
  await screen.findByText('已排队，等待设备');
  expect(api.prepare).toHaveBeenCalledExactlyOnceWith({ ...payload,
    shape: { ...payload.shape, duration_seconds: 128.125, source_bytes: sourceBytes } }, scope, requestSignal);
});

it.each(['verified', 'unknown'])('uses verified input bytes when the audio limit is %s', async limit => {
  api.preview.mockImplementation(async (taskId: string) => limit === 'verified' ? verifiedPreview(taskId)
    : { task_id: taskId, source_audio_input: { status: 'unknown', source_bytes: sourceBytes, input_count: 1 } });
  render(<DeviceResourcePreparationPanel sourceTaskId="task-a"/>);
  expect(await screen.findByText(/本作品已核实的原声输入 260,204,973 字节/)).toBeVisible();
  expect(api.prepare).not.toHaveBeenCalled();
  fireEvent.change(screen.getByRole('spinbutton', { name: '处理时长（秒）' }), { target: { value: '122' } });
  fireEvent.change(screen.getByRole('spinbutton', { name: '同时使用的声音' }), { target: { value: '1' } });
  fireEvent.change(screen.getByRole('spinbutton', { name: '镜头数量' }), { target: { value: '3' } });
  fireEvent.click(screen.getByRole('button', { name: '开始准备基础媒体' }));
  await screen.findByText('已排队，等待设备');
  const expected = { ...payload, shape: { ...payload.shape, duration_seconds: 122,
    audio_input_count: 1, clip_count: 3, source_bytes: sourceBytes } };
  expect(api.preview.mock.calls).toEqual([['task-a'], ['task-a']]);
  expect(api.prepare).toHaveBeenCalledExactlyOnceWith(expected, scope, requestSignal);
  expect(JSON.parse(localStorage.getItem(key())!).payload).toEqual(expected);
});

it('ignores a late preview from a previous work and leaves general preparation unbound', async () => {
  let finishFirst!: (value: ReturnType<typeof verifiedPreview>) => void;
  api.preview.mockImplementationOnce(() => new Promise(resolve => { finishFirst = resolve; }))
    .mockResolvedValueOnce(verifiedPreview('task-b', 51_000_000));
  const view = render(<DeviceResourcePreparationPanel sourceTaskId="task-a"/>);
  await waitFor(() => expect(api.preview).toHaveBeenCalledWith('task-a'));
  view.rerender(<DeviceResourcePreparationPanel sourceTaskId="task-b"/>);
  await screen.findByText(/本作品已核实的原声输入 51,000,000 字节/);
  await act(async () => finishFirst(verifiedPreview('task-a')));
  expect(screen.queryByText(/260,204,973 字节/)).not.toBeInTheDocument();
  view.rerender(<DeviceResourcePreparationPanel/>);
  expect(screen.queryByText(/51,000,000 字节/)).not.toBeInTheDocument();
  fireEvent.change(screen.getByRole('spinbutton', { name: '处理时长（秒）' }), { target: { value: '17' } });
  fireEvent.click(screen.getByRole('button', { name: '开始准备基础媒体' }));
  await screen.findByText('已排队，等待设备');
  expect(api.preview).toHaveBeenCalledTimes(2);
  expect(api.prepare).toHaveBeenCalledExactlyOnceWith(payload, scope, requestSignal);
});

it('clears revoked source facts on submit and asks the user to review the updated preparation', async () => {
  api.preview.mockResolvedValueOnce(verifiedPreview('task-a'))
    .mockRejectedValue(new ApiRequestError(403, '作品不可访问'));
  render(<DeviceResourcePreparationPanel sourceTaskId="task-a"/>);
  await screen.findByText(/本作品已核实的原声输入 260,204,973 字节/);
  fireEvent.click(screen.getByRole('button', { name: '开始准备基础媒体' }));
  await screen.findByRole('alert');
  expect(screen.getByText(/暂未核实本作品的原声输入大小/)).toBeVisible();
  expect(screen.queryByText(/260,204,973 字节/)).not.toBeInTheDocument();
  expect(localStorage.getItem(key())).toBeNull();
  expect(api.prepare).not.toHaveBeenCalled();
});

it('does not submit the previous work when navigation overtakes the final preview check', async () => {
  let finishSubmitCheck!: (value: ReturnType<typeof verifiedPreview>) => void;
  api.preview.mockResolvedValueOnce(verifiedPreview('task-a'))
    .mockImplementationOnce(() => new Promise(resolve => { finishSubmitCheck = resolve; }))
    .mockResolvedValue(verifiedPreview('task-b', 51_000_000));
  const view = render(<DeviceResourcePreparationPanel sourceTaskId="task-a"/>);
  await screen.findByText(/本作品已核实的原声输入 260,204,973 字节/);
  fireEvent.click(screen.getByRole('button', { name: '开始准备基础媒体' }));
  await waitFor(() => expect(api.preview).toHaveBeenNthCalledWith(2, 'task-a'));
  view.rerender(<DeviceResourcePreparationPanel sourceTaskId="task-b"/>);
  await screen.findByText(/本作品已核实的原声输入 51,000,000 字节/);
  await act(async () => finishSubmitCheck(verifiedPreview('task-a')));
  expect(await screen.findByRole('alert')).toBeVisible();
  expect(localStorage.getItem(key())).toBeNull();
  expect(api.prepare).not.toHaveBeenCalled();
});

it('hides the old source immediately on a cross-window member change even if the new status is denied', async () => {
  storeLocalMemberToken('member-a');
  let finishOldPreview!: (value: ReturnType<typeof verifiedPreview>) => void;
  api.preview.mockResolvedValueOnce(verifiedPreview('task-a'))
    .mockImplementationOnce(() => new Promise(resolve => { finishOldPreview = resolve; }));
  render(<DeviceResourcePreparationPanel sourceTaskId="task-a"/>);
  await screen.findByText(/本作品已核实的原声输入 260,204,973 字节/);
  fireEvent.click(screen.getByRole('button', { name: '重新读取状态' }));
  await waitFor(() => expect(api.preview).toHaveBeenCalledTimes(2));

  let denyStatus!: (reason: Error) => void;
  api.status.mockImplementationOnce(() => new Promise((_resolve, reject) => { denyStatus = reject; }));
  act(() => {
    localStorage.setItem(LOCAL_MEMBER_TOKEN_STORAGE_KEY, 'member-b');
    window.dispatchEvent(new StorageEvent('storage', { key: LOCAL_MEMBER_TOKEN_STORAGE_KEY }));
  });
  expect(screen.queryByText(/原声输入|核实本作品/)).not.toBeInTheDocument();
  expect(screen.getByText('正在读取本机准备状态')).toBeVisible();

  await act(async () => denyStatus(new ApiRequestError(403, 'private-fixture-permission')));
  expect(screen.getByRole('alert')).toHaveTextContent('当前成员不能读取设备状态');
  expect(screen.queryByText(/private-fixture-permission/)).not.toBeInTheDocument();
  await act(async () => finishOldPreview(verifiedPreview('task-a')));
  expect(screen.queryByText(/260,204,973 字节/)).not.toBeInTheDocument();
});

it('does not create a UUID or send a request when a same-page member change overtakes the final preview', async () => {
  storeLocalMemberToken('member-a');
  let finishSubmitCheck!: (value: ReturnType<typeof verifiedPreview>) => void;
  api.preview.mockResolvedValueOnce(verifiedPreview('task-a'))
    .mockImplementationOnce(() => new Promise(resolve => { finishSubmitCheck = resolve; }))
    .mockResolvedValueOnce(verifiedPreview('task-a', 51_000_000));
  render(<DeviceResourcePreparationPanel sourceTaskId="task-a"/>);
  await screen.findByText(/本作品已核实的原声输入 260,204,973 字节/);
  fireEvent.click(screen.getByRole('button', { name: '开始准备基础媒体' }));
  await waitFor(() => expect(api.preview).toHaveBeenCalledTimes(2));

  api.status.mockResolvedValue({ ...status, actor_scope: otherScope });
  act(() => storeLocalMemberToken('member-b'));
  expect(screen.queryByText(/260,204,973 字节/)).not.toBeInTheDocument();
  await screen.findByText(/51,000,000 字节/);
  await act(async () => finishSubmitCheck(verifiedPreview('task-a')));

  expect(screen.getByText(/51,000,000 字节/)).toBeVisible();
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  expect(crypto.randomUUID).not.toHaveBeenCalled();
  expect(localStorage.getItem(key())).toBeNull();
  expect(localStorage.getItem(key(otherScope))).toBeNull();
  expect(api.prepare).not.toHaveBeenCalled();
});

it('retries a stored source-bound preparation with its frozen bytes after opening another work', async () => {
  const frozen = { ...payload, shape: { ...payload.shape, source_bytes: sourceBytes, overlay_count: 5, template_count: 4 } };
  localStorage.setItem(key(), JSON.stringify({ scope, payload: frozen }));
  render(<DeviceResourcePreparationPanel sourceTaskId="task-other"/>);
  await screen.findByRole('button', { name: '继续这次准备' });
  const layers = screen.getByRole('spinbutton', { name: '图文与字幕总层数' });
  expect(layers).toHaveValue(5);
  expect(layers).toBeDisabled();
  expect(screen.getByRole('spinbutton', { name: '动画模板层数' })).toHaveValue(4);
  expect(api.prepare).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: '继续这次准备' }));
  await screen.findByText('已排队，等待设备');
  expect(api.preview).not.toHaveBeenCalled();
  expect(api.prepare).toHaveBeenCalledExactlyOnceWith(frozen, scope, requestSignal);
  expect(crypto.randomUUID).not.toHaveBeenCalled();
});

it('only shows the saved preparation to its original member and resumes its exact frozen request', async () => {
  storeLocalMemberToken('member-a');
  const frozen = { ...payload, shape: { ...payload.shape, source_bytes: sourceBytes } };
  const saved = JSON.stringify({ scope, payload: frozen });
  localStorage.setItem(key(), saved);
  render(<DeviceResourcePreparationPanel/>);
  await screen.findByRole('button', { name: '继续这次准备' });
  fireEvent.click(screen.getByText('本次准备记录'));
  expect(screen.getByText(/原声输入下限 260,204,973 字节/)).toBeVisible();

  api.status.mockResolvedValue({ ...status, actor_scope: otherScope });
  act(() => storeLocalMemberToken('member-b'));
  expect(screen.queryByText(/260,204,973 字节/)).not.toBeInTheDocument();
  expect(await screen.findByRole('button', { name: '开始准备基础媒体' })).toBeEnabled();
  expect(localStorage.getItem(key())).toBe(saved);

  api.status.mockResolvedValue(status);
  act(() => storeLocalMemberToken('member-a'));
  fireEvent.click(await screen.findByRole('button', { name: '继续这次准备' }));
  await screen.findByText('已排队，等待设备');
  expect(api.prepare).toHaveBeenCalledExactlyOnceWith(frozen, scope, requestSignal);
  expect(crypto.randomUUID).not.toHaveBeenCalled();
  expect(api.preview).not.toHaveBeenCalled();
});

it('starts cutoff measurement only on explicit submit and reopens the same recorded receipt', async () => {
  const recorded = { ...cutQueued, state: 'done', mp4_cut_measurement: 'recorded' };
  api.prepare.mockResolvedValue(cutQueued);
  api.read.mockResolvedValue(recorded);
  api.finalize.mockResolvedValue({ ...recorded, profile_published: true, normal_work_started: false });
  const first = render(<DeviceResourcePreparationPanel/>);
  await screen.findByText('基础媒体尚未准备');
  const checkbox = screen.getByRole('checkbox', { name: '同时测量 MP4 截取' });
  fireEvent.click(checkbox);
  fireEvent.change(screen.getByRole('spinbutton', { name: '处理时长（秒）' }), { target: { value: '0.5' } });
  expect(screen.getByRole('button', { name: '开始准备基础媒体' })).toBeDisabled();
  expect(api.prepare).not.toHaveBeenCalled();
  fireEvent.change(screen.getByRole('spinbutton', { name: '处理时长（秒）' }), { target: { value: '17' } });
  const beforeSubmit = Date.now();
  fireEvent.click(screen.getByRole('button', { name: '开始准备基础媒体' }));
  await screen.findByText('本次包含 MP4 截取测量，请等待设备完成。');
  const submittedAt = JSON.parse(localStorage.getItem(key())!).submittedAt;
  expect(Date.parse(submittedAt)).toBeGreaterThanOrEqual(beforeSubmit);
  expect(Date.parse(submittedAt)).toBeLessThanOrEqual(Date.now());
  expect(api.prepare).toHaveBeenCalledWith(cutPayload, scope, requestSignal);
  expect(checkbox).toBeChecked();
  expect(checkbox).toBeDisabled();
  expect(screen.queryByRole('button', { name: '复制截取准备回执编号' })).not.toBeInTheDocument();
  first.unmount();

  render(<DeviceResourcePreparationPanel/>);
  await screen.findByText('MP4 截取测量已记录。');
  expect(screen.queryByText(cutId)).not.toBeInTheDocument();
  expect(screen.getByText(/回到原片截取，按发起时间选择准备记录/)).toBeVisible();
  expect(api.read).toHaveBeenCalledWith(cutId, scope);
  fireEvent.click(screen.getByRole('button', { name: '核验并启用' }));
  await screen.findByText(/设备准备已启用/);
  expect(api.finalize).toHaveBeenCalledWith(cutId, scope, requestSignal);
  expect(api.prepare).toHaveBeenCalledTimes(1);
  expect(screen.getByRole('checkbox', { name: '同时测量 MP4 截取' })).not.toBeChecked();
  expect(screen.queryByRole('button', { name: '复制截取准备回执编号' })).not.toBeInTheDocument();
  fireEvent.click(screen.getByText('本次准备记录'));
  expect(screen.getByText(/发起于 .*设置中的基础媒体准备/)).toBeVisible();
  expect(JSON.parse(localStorage.getItem(key())!).submittedAt).toBe(submittedAt);
  expect(screen.queryByText(payload.request_id, { exact: false })).not.toBeInTheDocument();
  expect(screen.queryByText(cutId)).not.toBeInTheDocument();
});

it.each([
  { submitted: payload, result: { ...done, mp4_cut_measurement: 'not_requested' }, label: '本次准备不包含 MP4 截取。' },
  { submitted: cutPayload, result: { ...done, id: cutId }, label: '暂时无法确认本次是否完成了 MP4 截取测量。' },
  { submitted: cutPayload, result: { ...cutQueued, state: 'failed' }, label: '本次未完成 MP4 截取测量。' },
  { submitted: payload, result: { ...cutQueued, state: 'done', mp4_cut_measurement: 'recorded' }, label: '暂时无法确认本次是否完成了 MP4 截取测量。' },
])('shows $label without a copyable receipt number', async ({ submitted, result, label }) => {
  localStorage.setItem(key(), JSON.stringify({ scope, payload: submitted, workId: result.id }));
  api.read.mockResolvedValue(result);
  render(<DeviceResourcePreparationPanel/>);
  expect(await screen.findByText(label)).toBeVisible();
  expect(screen.queryByText(/回到原片截取，按发起时间选择准备记录/)).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '复制截取准备回执编号' })).not.toBeInTheDocument();
  expect(api.prepare).not.toHaveBeenCalled();
});

it('clears the previous member’s measurement receipt when the preparation scope changes', async () => {
  localStorage.setItem(key(), JSON.stringify({ scope, payload: cutPayload, workId: cutId, finalized: true }));
  api.read.mockResolvedValue({ ...cutQueued, state: 'done', mp4_cut_measurement: 'recorded' });
  render(<DeviceResourcePreparationPanel/>);
  await screen.findByText('MP4 截取测量已记录。');
  api.read.mockClear();
  api.status.mockResolvedValue({ ...status, actor_scope: otherScope });
  fireEvent.click(screen.getByRole('button', { name: '重新读取状态' }));
  await waitFor(() => expect(screen.queryByText('MP4 截取测量已记录。')).not.toBeInTheDocument());
  expect(screen.getByRole('checkbox', { name: '同时测量 MP4 截取' })).not.toBeChecked();
  expect(api.read).not.toHaveBeenCalled();
  expect(api.prepare).not.toHaveBeenCalled();
});

it('restores unknown submissions after refresh without automatically submitting a replacement', async () => {
  const original={...payload,shape:{...payload.shape,overlay_count:3,template_count:1,native_command:true}};
  localStorage.setItem(key(), JSON.stringify({ scope, payload:original }));
  render(<DeviceResourcePreparationPanel/>);
  await screen.findByRole('button', { name: '继续这次准备' });
  expect(screen.getByRole('spinbutton', { name: '处理时长（秒）' })).toHaveValue(17);
  expect(screen.getByRole('spinbutton', { name: '图文与字幕总层数' })).toHaveValue(3);
  expect(screen.getByRole('spinbutton', { name: '动画模板层数' })).toHaveValue(1);
  expect(screen.getByRole('checkbox', { name: '同时准备程序化制作' })).toBeChecked();
  expect(api.prepare).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: '继续这次准备' }));
  await screen.findByText('已排队，等待设备');
  expect(api.prepare).toHaveBeenCalledWith(original, scope, requestSignal);
  expect(crypto.randomUUID).not.toHaveBeenCalled();
});

it('observes a saved queue identity and enables only after verified finalization and a fresh profile read', async () => {
  localStorage.setItem(key(), JSON.stringify({ scope, payload, workId: queued.id }));
  api.read.mockResolvedValue(done);
  api.finalize.mockImplementation(async () => {
    api.status.mockResolvedValue({ ...status, profile_status: 'available', revision: 1,
      available_operations: ['cpu_render', 'cpu_audio', 'clip_preview'] });
    return { ...done, profile_published: true, normal_work_started: false, revision: 1 };
  });
  render(<DeviceResourcePreparationPanel/>);
  fireEvent.click(await screen.findByRole('button', { name: '核验并启用' }));
  expect(await screen.findByText('基础媒体准备已记录')).toBeVisible();
  expect(screen.getByText(/请回到作品查看制作进度/)).toBeVisible();
  expect(api.read).toHaveBeenCalledWith(queued.id, scope);
  expect(api.finalize).toHaveBeenCalledWith(queued.id, scope, requestSignal);
  expect(api.prepare).not.toHaveBeenCalled();
});

it('retains the original completed request when publication is not confirmed', async () => {
  localStorage.setItem(key(), JSON.stringify({ scope, payload, workId: queued.id }));
  api.read.mockResolvedValue(done);
  api.finalize.mockResolvedValue({ ...done, profile_published: false, normal_work_started: false });
  render(<DeviceResourcePreparationPanel/>);
  fireEvent.click(await screen.findByRole('button', { name: '核验并启用' }));
  await screen.findByRole('alert');
  expect(JSON.parse(localStorage.getItem(key())!).finalized).not.toBe(true);
  expect(screen.getByRole('button', { name: '核验并启用' })).toBeEnabled();
  expect(api.prepare).not.toHaveBeenCalled();
});

it('does not reuse an earlier identity request when the current identity changes before submission', async () => {
  localStorage.setItem(key(), JSON.stringify({ scope, payload }));
  render(<DeviceResourcePreparationPanel/>);
  const resume = await screen.findByRole('button', { name: '继续这次准备' });
  api.status.mockResolvedValue({ ...status, actor_scope: otherScope });
  fireEvent.click(resume);
  await screen.findByRole('alert');
  expect(api.prepare).not.toHaveBeenCalled();
  expect(api.read).not.toHaveBeenCalled();
  expect(localStorage.getItem(key(otherScope))).toBeNull();
  expect(JSON.parse(localStorage.getItem(key())!).payload).toEqual(payload);
});

it('does not submit when the original input cannot be persisted', async () => {
  render(<DeviceResourcePreparationPanel/>);
  await screen.findByText('基础媒体尚未准备');
  const write = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new DOMException('full', 'QuotaExceededError'); });
  fireEvent.click(screen.getByRole('button', { name: '开始准备基础媒体' }));
  await screen.findByRole('alert');
  expect(api.prepare).not.toHaveBeenCalled();
  write.mockRestore();
});

it('keeps failed preparation bound until it is explicitly finalized without starting new work', async () => {
  localStorage.setItem(key(), JSON.stringify({ scope, payload, workId: queued.id }));
  const failed = { ...queued, state: 'failed', failure_code: 'device_preparation_sampling_incomplete', wait_reason: 'internal-fixture-status',
    failure_reason: '资源采样不完整，未启用新的资源档。', repair_action: '确认结束后重新准备相同规格。' };
  api.read.mockResolvedValue(failed);
  api.finalize.mockResolvedValue({ ...failed, profile_published: false, normal_work_started: false });
  render(<DeviceResourcePreparationPanel/>);
  expect(await screen.findByRole('alert')).toHaveTextContent('本次未完成所需测量');
  expect(screen.getByText('请先确认结束这次准备，再按需要重新准备。')).toBeVisible();
  expect(screen.queryByText(failed.failure_reason)).not.toBeInTheDocument();
  fireEvent.click(await screen.findByRole('button', { name: '确认结束' }));
  await screen.findByText(/这次准备已结束/);
  expect(api.prepare).not.toHaveBeenCalled();
  expect(screen.getByRole('button', { name: '重新准备基础媒体' })).toBeEnabled();
  const nextId = '3df004ea-d5c9-4ef8-ab73-c1c5e0507eb3';
  vi.mocked(crypto.randomUUID).mockReturnValueOnce(nextId);
  fireEvent.change(screen.getByRole('spinbutton', { name: '处理时长（秒）' }), { target: { value: '23' } });
  fireEvent.click(screen.getByRole('button', { name: '重新准备基础媒体' }));
  await screen.findByText('已排队，等待设备');
  expect(api.prepare).toHaveBeenCalledWith({ ...payload, request_id: nextId,
    shape: { ...payload.shape, duration_seconds: 23 } }, scope, requestSignal);
});

it.each([false, true])('corrects only a known 422 rejection and preserves earlier cuts (%s)', async (hasEarlier) => {
  const earlierCuts = [{ workId: 'a'.repeat(32), width_px: 1280, height_px: 720, frame_rate: 30, duration_seconds: 20 }];
  if (hasEarlier) localStorage.setItem(key(), JSON.stringify({ scope, cleared: true, earlierCuts }));
  api.prepare.mockRejectedValueOnce(new ApiRequestError(422, '{"detail":"规格格式不匹配"}'));
  render(<DeviceResourcePreparationPanel/>);
  await screen.findByText('基础媒体尚未准备');
  fireEvent.click(screen.getByRole('button', { name: '开始准备基础媒体' }));
  const correct = await screen.findByRole('button', { name: '调整准备设置' });
  expect(screen.getByRole('spinbutton', { name: '镜头数量' })).toBeDisabled();
  fireEvent.click(correct);
  await waitFor(() => expect(screen.getByRole('spinbutton', { name: '镜头数量' })).toBeEnabled());
  if (hasEarlier) expect(JSON.parse(localStorage.getItem(key())!)).toEqual({ scope, cleared: true, earlierCuts });
  else expect(localStorage.getItem(key())).toBeNull();
  expect(api.prepare).toHaveBeenCalledTimes(1);
});

it('retains fixed input on a 409 refusal without assuming that submission never happened', async () => {
  api.prepare.mockRejectedValueOnce(new ApiRequestError(409, '{"detail":"原准备仍在处理"}'));
  render(<DeviceResourcePreparationPanel/>);
  await screen.findByText('基础媒体尚未准备');
  fireEvent.click(screen.getByRole('button', { name: '开始准备基础媒体' }));
  await screen.findByRole('alert');
  expect(screen.getByRole('button', { name: '继续这次准备' })).toBeEnabled();
  expect(screen.queryByRole('button', { name: '调整准备设置' })).not.toBeInTheDocument();
  expect(screen.getByRole('spinbutton', { name: '镜头数量' })).toBeDisabled();
  expect(JSON.parse(localStorage.getItem(key())!).payload.request_id).toBe(uuid);
});

it('keeps a known queue identity after a read failure and retries GET rather than POST', async () => {
  localStorage.setItem(key(), JSON.stringify({ scope, payload, workId: queued.id }));
  api.read.mockRejectedValueOnce(new ApiRequestError(503, '{"detail":"private-fixture-status /api/internal"}')).mockResolvedValueOnce(queued);
  render(<DeviceResourcePreparationPanel/>);
  expect(await screen.findByRole('alert')).toHaveTextContent('暂时无法确认本次操作的结果');
  expect(screen.queryByText(/private-fixture-status/)).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: '更新准备进度' }));
  await screen.findByText('已排队，等待设备');
  await waitFor(() => expect(api.read).toHaveBeenCalledTimes(2));
  expect(api.prepare).not.toHaveBeenCalled();
});
