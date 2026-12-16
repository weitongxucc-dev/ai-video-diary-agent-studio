import type { CpuPreparationRequest, CpuPreparationShape } from '@/lib/api/device-preparation';

export type CpuPreparationAttempt = {
  scope: string;
  payload: CpuPreparationRequest;
  submittedAt?: string;
  workId?: string;
  finalized?: boolean;
  inputRejected?: boolean;
};

export const cpuPreparationAttemptKey = (scope: string) => `yaohe:cpu-preparation:v1:${scope}`;
const shapeKeys = ['width_px', 'height_px', 'frame_rate', 'duration_seconds', 'clip_count', 'audio_input_count', 'sample_rate', 'channels'];
type CutPreparation = Pick<CpuPreparationShape, 'width_px' | 'height_px' | 'duration_seconds' | 'frame_rate'> & { workId: string; submittedAt?: string };
type StoredPreparation = (CpuPreparationAttempt | { scope: string; cleared: true }) & { earlierCuts?: CutPreparation[] };
const cutWorkId = /^[0-9a-f]{32}$/;

const preparationTime = new Intl.DateTimeFormat('zh-CN', {
  year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit',
  hourCycle: 'h23',
});

export function formatCpuPreparationTime(submittedAt?: string): string {
  const date = typeof submittedAt === 'string' ? new Date(submittedAt) : null;
  return date && Number.isFinite(date.getTime()) ? `发起于 ${preparationTime.format(date)}` : '发起时间未记录';
}

export function isPreparationSourceBytes(value: number): boolean {
  return Number.isSafeInteger(value) && value > 0;
}

function readStoredPreparation(scope: string): StoredPreparation | null {
  const raw = localStorage.getItem(cpuPreparationAttemptKey(scope));
  if (!raw) return null;
  const value = JSON.parse(raw) as StoredPreparation;
  if (!value || value.scope !== scope || value.earlierCuts !== undefined && (!Array.isArray(value.earlierCuts)
      || value.earlierCuts.some(cut => !cut || typeof cut.workId !== 'string' || !cutWorkId.test(cut.workId)
        || [cut.width_px, cut.height_px, cut.frame_rate, cut.duration_seconds].some(item => !Number.isFinite(item) || item <= 0)))) {
    throw new Error('本机保存的原准备记录无法核对；未创建替代请求。');
  }
  if ('cleared' in value && value.cleared === true) return value;
  if (!('payload' in value) || value.payload?.kind !== 'cpu'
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

export function readCpuPreparationAttempt(scope: string): CpuPreparationAttempt | null {
  const value = readStoredPreparation(scope);
  return value && 'payload' in value ? value : null;
}

function cutFromAttempt(attempt: CpuPreparationAttempt): CutPreparation | null {
  const { width_px, height_px, frame_rate, duration_seconds, measure_mp4_cut } = attempt.payload.shape;
  return measure_mp4_cut === true && attempt.workId && cutWorkId.test(attempt.workId)
    ? { workId: attempt.workId, width_px, height_px, frame_rate, duration_seconds, submittedAt: attempt.submittedAt } : null;
}

export function readCpuCutPreparations(scope: string) {
  const saved = readStoredPreparation(scope);
  const latest = saved && 'payload' in saved ? cutFromAttempt(saved) : null;
  const earlier = saved?.earlierCuts ?? [];
  return latest ? [latest, ...earlier.filter(cut => cut.workId !== latest.workId)] : earlier;
}

export function saveCpuPreparationAttempt(attempt: CpuPreparationAttempt) {
  // Persist before submitting so a lost response retains the original UUID.
  const saved = readStoredPreparation(attempt.scope);
  const earlier = saved?.earlierCuts ?? [];
  const retiring = saved && 'payload' in saved && saved.payload.request_id !== attempt.payload.request_id
    ? cutFromAttempt(saved) : null;
  const earlierCuts = retiring ? [retiring, ...earlier.filter(cut => cut.workId !== retiring.workId)] : earlier;
  const submittedAt = saved && 'payload' in saved && saved.payload.request_id === attempt.payload.request_id
    ? saved.submittedAt ?? attempt.submittedAt : attempt.submittedAt;
  const next = { scope: attempt.scope, payload: attempt.payload, submittedAt, workId: attempt.workId,
    finalized: attempt.finalized, inputRejected: attempt.inputRejected, ...(earlierCuts.length ? { earlierCuts } : {}) };
  localStorage.setItem(cpuPreparationAttemptKey(attempt.scope), JSON.stringify(next));
}

/** Correcting a rejected request discards only the current draft. */
export function clearCpuPreparationAttempt(scope: string) {
  const earlierCuts = readCpuCutPreparations(scope);
  if (earlierCuts.length) localStorage.setItem(cpuPreparationAttemptKey(scope), JSON.stringify({ scope, cleared: true, earlierCuts }));
  else localStorage.removeItem(cpuPreparationAttemptKey(scope));
}
