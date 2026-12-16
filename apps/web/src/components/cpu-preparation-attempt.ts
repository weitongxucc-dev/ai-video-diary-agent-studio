import type { CpuPreparationRequest, CpuPreparationShape } from '@/lib/api/device-preparation';

export type CpuPreparationAttempt = {
  scope: string;
  payload: CpuPreparationRequest;
  submittedAt?: string;
  sourceTaskId?: string;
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
      || value.sourceTaskId !== undefined && (typeof value.sourceTaskId !== 'string' || !value.sourceTaskId.trim())
      || value.workId !== undefined && (typeof value.workId !== 'string' || !value.workId)
      || value.finalized !== undefined && typeof value.finalized !== 'boolean'
      || value.inputRejected !== undefined && (typeof value.inputRejected !== 'boolean' || Boolean(value.workId))) {
    throw new Error('本机保存的原准备记录无法核对；未创建替代请求。');
  }
  return value;
}

export function readCpuPreparationAttempt(scope: string): CpuPreparationAttempt | null {
  return currentAttempt(readStoredPreparation(scope));
}

function currentAttempt(value: StoredPreparation | null): CpuPreparationAttempt | null {
  return value && 'payload' in value ? value : null;
}

export function isSameCpuPreparationAttempt(current: CpuPreparationAttempt | null, expected: CpuPreparationAttempt | null): boolean {
  return current?.scope === expected?.scope
    && current?.payload.request_id === expected?.payload.request_id
    && current?.workId === expected?.workId
    && current?.sourceTaskId === expected?.sourceTaskId
    && Boolean(current?.finalized) === Boolean(expected?.finalized)
    && Boolean(current?.inputRejected) === Boolean(expected?.inputRejected);
}

function cutFromAttempt(attempt: CpuPreparationAttempt): CutPreparation | null {
  const { width_px, height_px, frame_rate, duration_seconds, measure_mp4_cut } = attempt.payload.shape;
  return measure_mp4_cut === true && attempt.workId && cutWorkId.test(attempt.workId)
    ? { workId: attempt.workId, width_px, height_px, frame_rate, duration_seconds, submittedAt: attempt.submittedAt } : null;
}

export function readCpuCutPreparations(scope: string) {
  return cutPreparations(readStoredPreparation(scope));
}

function cutPreparations(saved: StoredPreparation | null) {
  const attempt = currentAttempt(saved);
  const latest = attempt ? cutFromAttempt(attempt) : null;
  const earlier = saved?.earlierCuts ?? [];
  return latest ? [latest, ...earlier.filter(cut => cut.workId !== latest.workId)] : earlier;
}

async function updateAttempt(scope: string, expected: CpuPreparationAttempt | null, signal: AbortSignal | undefined,
  update: (saved: StoredPreparation | null, key: string) => void): Promise<boolean> {
  const key = cpuPreparationAttemptKey(scope);
  const compareAndWrite = () => {
    signal?.throwIfAborted();
    const saved = readStoredPreparation(scope);
    if (!isSameCpuPreparationAttempt(currentAttempt(saved), expected)) return false;
    update(saved, key);
    return true;
  };
  return navigator.locks ? navigator.locks.request(key, { signal }, compareAndWrite) : compareAndWrite();
}

export function saveCpuPreparationAttempt(attempt: CpuPreparationAttempt, expected: CpuPreparationAttempt | null, signal?: AbortSignal) {
  return updateAttempt(attempt.scope, expected, signal, (saved, key) => {
    const current = currentAttempt(saved);
    const sameRequest = current?.payload.request_id === attempt.payload.request_id;
    const earlierCuts = sameRequest ? saved?.earlierCuts ?? [] : cutPreparations(saved);
    const submittedAt = (sameRequest ? current?.submittedAt : undefined) ?? attempt.submittedAt;
    const { scope, payload, sourceTaskId, workId, finalized, inputRejected } = attempt;
    const next = { scope, payload, submittedAt, sourceTaskId, workId, finalized, inputRejected,
      ...(earlierCuts.length ? { earlierCuts } : {}) };
    localStorage.setItem(key, JSON.stringify(next));
  });
}

/** Correcting a rejected request discards only the current draft. */
export function clearCpuPreparationAttempt(expected: CpuPreparationAttempt, signal?: AbortSignal) {
  return updateAttempt(expected.scope, expected, signal, (saved, key) => {
    const earlierCuts = cutPreparations(saved);
    if (earlierCuts.length) localStorage.setItem(key, JSON.stringify({ scope: expected.scope, cleared: true, earlierCuts }));
    else localStorage.removeItem(key);
  });
}
