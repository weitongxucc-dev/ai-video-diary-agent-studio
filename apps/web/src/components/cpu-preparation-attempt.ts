import type { CpuPreparationRequest, CpuPreparationShape } from '@/lib/api/device-preparation';

export type CpuPreparationAttempt = {
  scope: string;
  payload: CpuPreparationRequest;
  workId?: string;
  finalized?: boolean;
  inputRejected?: boolean;
};

export const cpuPreparationAttemptKey = (scope: string) => `yaohe:cpu-preparation:v1:${scope}`;
const shapeKeys = ['width_px', 'height_px', 'frame_rate', 'duration_seconds', 'clip_count', 'audio_input_count', 'sample_rate', 'channels'];

export function isPreparationSourceBytes(value: number): boolean {
  return Number.isSafeInteger(value) && value > 0;
}

export function readCpuPreparationAttempt(scope: string): CpuPreparationAttempt | null {
  const raw = localStorage.getItem(cpuPreparationAttemptKey(scope));
  if (!raw) return null;
  const value = JSON.parse(raw) as CpuPreparationAttempt;
  if (!value || value.scope !== scope || value.payload?.kind !== 'cpu'
      || !/^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value.payload.request_id)
      || !value.payload.shape || Object.keys(value.payload.shape).some(key =>
        ![...shapeKeys, 'source_bytes', 'overlay_count', 'template_count', 'native_command', 'measure_mp4_cut'].includes(key))
      || value.payload.shape.source_bytes !== undefined && !isPreparationSourceBytes(value.payload.shape.source_bytes)
      || ['overlay_count', 'template_count'].some(key => {
        const count = value.payload.shape[key as 'overlay_count' | 'template_count'];
        return count !== undefined && (!Number.isInteger(count) || count < 0);
      })
      || (value.payload.shape.template_count ?? 0) > (value.payload.shape.overlay_count ?? 0)
      || value.payload.shape.native_command !== undefined && typeof value.payload.shape.native_command !== 'boolean'
      || value.payload.shape.measure_mp4_cut !== undefined && typeof value.payload.shape.measure_mp4_cut !== 'boolean'
      || shapeKeys.some(key => {
        const item = value.payload.shape[key as keyof CpuPreparationShape];
        return typeof item !== 'number' || !Number.isFinite(item) || item <= 0
          || key !== 'duration_seconds' && !Number.isInteger(item);
      })
      || value.payload.shape.width_px % 2 !== 0 || value.payload.shape.height_px % 2 !== 0
      || value.workId !== undefined && (typeof value.workId !== 'string' || !value.workId)
      || value.finalized !== undefined && typeof value.finalized !== 'boolean'
      || value.inputRejected !== undefined && (typeof value.inputRejected !== 'boolean' || Boolean(value.workId))) {
    throw new Error('本机保存的原准备记录无法核对；未创建替代请求。');
  }
  return value;
}

export function saveCpuPreparationAttempt(attempt: CpuPreparationAttempt) {
  // Persist before submitting so a lost response retains the original UUID.
  localStorage.setItem(cpuPreparationAttemptKey(attempt.scope), JSON.stringify(attempt));
}
