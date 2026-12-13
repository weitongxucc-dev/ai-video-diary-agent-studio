import { request } from './transport';

export type DeviceResourceStatus = {
  platform: string;
  cpu_preparation_supported: boolean;
  preparation_configured: boolean;
  actor_scope: string;
  profile_status: 'unprepared' | 'available' | 'invalid';
  revision: number | null;
  build_identity?: string | null;
  available_operations: string[];
  media_execution_ready: boolean;
  status_endpoint: string;
  prepare_endpoint: string;
  message: string;
  repair_action: string | null;
  production_blocker?: string | null;
};

export type SavedDeviceProfileSummary =
  | { status: 'saved'; revision: number }
  | { status: 'missing' | 'device_unbound' | 'device_mismatch' | 'unreadable'; revision: null };

export type CpuPreparationShape = {
  width_px: number;
  height_px: number;
  frame_rate: number;
  duration_seconds: number;
  clip_count: number;
  audio_input_count: number;
  sample_rate: number;
  channels: number;
  source_bytes?: number;
  overlay_count?: number;
  template_count?: number;
  native_command?: boolean;
  measure_mp4_cut?: boolean;
};

export type CpuPreparationRequest = {
  request_id: string;
  kind: 'cpu';
  shape: CpuPreparationShape;
};

export type NarrationPreparationRequest = {
  request_id: string;
  kind: 'narration';
  shape: {
    task_id?: string;
    voice_profile_id: string;
    voice_version: string;
    language: 'zh' | 'en';
    text: string;
    output_duration_seconds: number;
    pronunciation_references: { id: string; version: string }[];
  };
};

export type ClipPreviewPreparationShape = { task_id: string } & (
  | { candidate_id: string; version_id: string; sequence: number; clip_id: string }
  | { base_version_id: string; operation_type: 'AdjustVisualEffects' | 'ChangeCrop' | 'ChangeClipSpeed';
      clip_ids: string[]; values: Record<string, number | string> }
);

export type ClipPreviewPreparationRequest = {
  request_id: string;
  kind: 'clip_preview';
  shape: ClipPreviewPreparationShape;
};

export function isClipPreviewPreparationShape(value: unknown): value is ClipPreviewPreparationShape {
  if (!value || typeof value !== 'object') return false;
  const shape = value as Record<string, unknown>;
  const isId = (id: unknown): id is string => typeof id === 'string' && id.length > 0 && id.length <= 200;
  if (!isId(shape.task_id)) return false;
  if ('candidate_id' in shape) {
    return Object.keys(shape).length === 5 && isId(shape.candidate_id) && isId(shape.version_id) && isId(shape.clip_id)
      && typeof shape.sequence === 'number' && Number.isInteger(shape.sequence) && shape.sequence > 0;
  }
  return Object.keys(shape).length === 5 && isId(shape.base_version_id)
    && ['AdjustVisualEffects', 'ChangeCrop', 'ChangeClipSpeed'].some(operation => operation === shape.operation_type)
    && Array.isArray(shape.clip_ids) && shape.clip_ids.length > 0 && shape.clip_ids.length <= 100 && shape.clip_ids.every(isId)
    && !!shape.values && typeof shape.values === 'object' && !Array.isArray(shape.values)
    && Object.values(shape.values).every(value => typeof value === 'string' || (typeof value === 'number' && Number.isFinite(value)));
}

export function parseClipPreviewPreparationDetail(detail: unknown) {
  if (!detail || typeof detail !== 'object') return null;
  const value = detail as Record<string, unknown>;
  if (value.code !== 'clip_preview_preparation_required' || value.kind !== 'clip_preview'
      || !isClipPreviewPreparationShape(value.shape) || typeof value.message !== 'string') return null;
  return { shape: value.shape, message: value.message };
}

export type DevicePreparationReceipt = {
  id: string;
  plan_id: string;
  state: string;
  wait_reason: string | null;
  failure_code?: string;
  failure_reason?: string;
  repair_action?: string;
  mp4_cut_measurement?: 'not_requested' | 'recorded' | 'unknown';
};

export type DevicePreparationFinalization = DevicePreparationReceipt & {
  profile_published: boolean;
  normal_work_started: false;
  revision?: number;
};

const root = '/api/device/resource-preparations';
const scopeHeaders = (scope: string) => ({ 'X-Device-Preparation-Scope': scope });

export function getSavedDeviceProfileSummary(signal: AbortSignal): Promise<SavedDeviceProfileSummary> {
  return request(`${root}/profile/summary`, { signal });
}

export async function getDeviceResourceStatus(signal?: AbortSignal): Promise<DeviceResourceStatus> {
  const value = await request<DeviceResourceStatus>(root, signal && { signal });
  if (!/^[0-9a-f]{64}$/.test(value.actor_scope)
      || typeof value.cpu_preparation_supported !== 'boolean' || typeof value.preparation_configured !== 'boolean'
      || !['unprepared', 'available', 'invalid'].includes(value.profile_status)
      || typeof value.media_execution_ready !== 'boolean'
      || typeof value.status_endpoint !== 'string' || typeof value.prepare_endpoint !== 'string'
      || typeof value.message !== 'string'
      || (value.repair_action != null && typeof value.repair_action !== 'string')
      || (value.production_blocker != null && typeof value.production_blocker !== "string")
      || !Array.isArray(value.available_operations)) {
    throw new Error('设备状态回执不完整，尚不能确认当前身份或准备条件。');
  }
  return value;
}

function receipt(value: DevicePreparationReceipt, expected?: string): DevicePreparationReceipt {
  if (!value || typeof value.id !== 'string' || !value.id || typeof value.plan_id !== 'string'
      || typeof value.state !== 'string' || (value.wait_reason != null && typeof value.wait_reason !== 'string')
      || (value.failure_code != null && typeof value.failure_code !== 'string')
      || (value.failure_reason != null && typeof value.failure_reason !== 'string')
      || (value.repair_action != null && typeof value.repair_action !== 'string')
      || expected !== undefined && value.id !== expected) {
    throw new Error('原设备准备回执身份无法核对，请保留原请求继续查询。');
  }
  return value;
}

export async function prepareCpuResources(payload: CpuPreparationRequest, scope: string, signal?: AbortSignal): Promise<DevicePreparationReceipt> {
  return receipt(await request(root, { method: 'POST', headers: scopeHeaders(scope), body: JSON.stringify(payload), signal }));
}

export async function prepareNarrationResources(payload: NarrationPreparationRequest, scope: string, signal?: AbortSignal): Promise<DevicePreparationReceipt> {
  return receipt(await request(root, { method: 'POST', headers: scopeHeaders(scope), body: JSON.stringify(payload), signal }));
}

export async function prepareClipPreviewResources(payload: ClipPreviewPreparationRequest, scope: string): Promise<DevicePreparationReceipt> {
  return receipt(await request(root, { method: 'POST', headers: scopeHeaders(scope), body: JSON.stringify(payload) }));
}

export async function getDevicePreparation(id: string, scope: string, signal?: AbortSignal): Promise<DevicePreparationReceipt> {
  return receipt(await request(`${root}/${encodeURIComponent(id)}`, {
    headers: scopeHeaders(scope), ...(signal && { signal }),
  }), id);
}

export async function finalizeDevicePreparation(id: string, scope: string, signal?: AbortSignal): Promise<DevicePreparationFinalization> {
  const value = await request<DevicePreparationFinalization>(`${root}/${encodeURIComponent(id)}/finalize`, {
    method: 'POST', headers: scopeHeaders(scope), body: '{}', ...(signal && { signal }),
  });
  receipt(value, id);
  return value;
}
