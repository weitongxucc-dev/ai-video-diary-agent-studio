"use client";

import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { AppSelect, AppSelectOption } from './AppSelect';
import {
  finalizeDevicePreparation, getDevicePreparation, getDeviceResourceStatus, prepareCpuResources,
  type CpuPreparationShape, type DevicePreparationReceipt,
  type DeviceResourceStatus,
} from '@/lib/api/device-preparation';
import { previewCreationExecution } from '@/lib/api/creation-tasks';
import { Button } from './ui/button';
import { IconButton } from './ui/icon-button';
import { RefreshCw } from 'lucide-react';
import styles from './DeviceResourcePreparationPanel.module.css';
import { ApiRequestError } from '@/lib/api/transport';
import { readLocalMemberToken, subscribeLocalMemberTokenChanges } from '@/lib/local-member-auth';

import {
  clearCpuPreparationAttempt, cpuPreparationAttemptKey, formatCpuPreparationTime, isPreparationSourceBytes,
  isSameCpuPreparationAttempt, readCpuPreparationAttempt, saveCpuPreparationAttempt,
  type CpuPreparationAttempt,
} from './cpu-preparation-attempt';

type SourceContext = { taskId: string; actorScope: string };
type PreparationDraft = {
  taskId: string | undefined;
  actorScope: string | undefined;
  ratio?: string;
  resolution?: string;
  duration?: string;
  clips?: string;
  overlays?: string;
  templates?: string;
};
const terminal = new Set(['done', 'failed', 'cancelled']);
const active = new Set(['waiting', 'blocked', 'granted', 'yield_requested']);
const defaultSpec = { ratio: '9:16', resolution: '1080', fps: '30', duration: '30', clips: '6', audioInputs: '2' };

type SourceInput = { bytes: number; count: number };
type WorkPreparation = {
  audio: SourceInput | null;
  sourceDuration: number | null;
  hasAudioInput: boolean;
  canvas: { width: number; height: number } | null;
  timeline: { version: string; clips: number; layers: number; duration: number } | null;
  picture: { version: string; layers: number } | null;
  pictureUnreadable: boolean;
};

function preparationRatio(width: number, height: number) {
  return width === height ? '1:1' : width < height ? '9:16' : '16:9';
}

function preparationDimensions(ratio: string, short: number) {
  const long = Math.round(short * 16 / 9);
  return ratio === '1:1' ? [short, short] : ratio === '9:16' ? [short, long] : [long, short];
}

async function readWorkPreparation(taskId: string): Promise<WorkPreparation | null> {
  try {
    const preview = await previewCreationExecution(taskId);
    if (preview.task_id !== taskId) return null;
    const input = preview.source_audio_input;
    const sourceDuration = input?.source_duration_seconds;
    const render = preview.render_specification;
    const timeline = render?.timeline_input;
    const picture = preview.picture_preparation;
    const pictureInput = typeof picture?.timeline_version_id === 'string' && picture.timeline_version_id.trim()
      && Number.isSafeInteger(picture.overlay_count) && picture.overlay_count > 0
      ? { version: picture.timeline_version_id, layers: picture.overlay_count } : null;
    return {
      audio: input?.source_bytes != null && isPreparationSourceBytes(input.source_bytes)
        && input.input_count != null && Number.isSafeInteger(input.input_count) && input.input_count > 0
        ? { bytes: input.source_bytes, count: input.input_count } : null,
      sourceDuration: typeof sourceDuration === 'number' && Number.isFinite(sourceDuration) && sourceDuration > 0
        ? sourceDuration : null,
      hasAudioInput: input !== undefined,
      canvas: render && Number.isSafeInteger(render.width_px) && render.width_px > 0
        && Number.isSafeInteger(render.height_px) && render.height_px > 0
        ? { width: render.width_px, height: render.height_px } : null,
      timeline: typeof timeline?.timeline_version_id === 'string' && timeline.timeline_version_id.trim()
        && Number.isSafeInteger(timeline.clip_count) && timeline.clip_count > 0
        && Number.isSafeInteger(timeline.overlay_count) && timeline.overlay_count >= 0
        && Number.isFinite(timeline.duration_seconds) && timeline.duration_seconds > 0
        ? { version: timeline.timeline_version_id, clips: timeline.clip_count,
          layers: timeline.overlay_count, duration: timeline.duration_seconds } : null,
      picture: pictureInput,
      pictureUnreadable: picture !== undefined && pictureInput === null,
    };
  } catch {
    return null;
  }
}

class PreparationNotice extends Error {}

function receiptLabel(receipt: DevicePreparationReceipt): string {
  return ({ waiting: '已排队，等待设备', blocked: '正在等待准备条件', granted: '正在准备基础媒体能力',
    yield_requested: '正在等待安全停止', done: '准备已完成，等待核验启用', failed: '本次准备未完成',
    cancelled: '本次准备已取消' } as Record<string, string>)[receipt.state] ?? '原准备结果尚不能确认';
}

export function DeviceResourcePreparationPanel({ sourceTaskId }: { sourceTaskId?: string } = {}) {
  const [status, setStatus] = useState<DeviceResourceStatus | null>(null);
  const [attempt, setAttempt] = useState<CpuPreparationAttempt | null>(null);
  const [receipt, setReceipt] = useState<DevicePreparationReceipt | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [storageError, setStorageError] = useState(false);
  const [fps, setFps] = useState(defaultSpec.fps);
  const [durationDraft, setDurationDraft] = useState<string | null>(null);
  const [audioInputsOverride, setAudioInputs] = useState<string | null>(null);
  const [preparationDraft, setPreparationDraft] = useState<PreparationDraft | null>(null);
  const [nativeCommand,setNativeCommand]=useState(false);
  const [measureMp4Cut, setMeasureMp4Cut] = useState(false);
  const [sourcePreview, setSourcePreview] = useState<{ context: SourceContext; input: WorkPreparation | null } | null>(null);
  const [sourceRefresh, setSourceRefresh] = useState(0);
  const cutDescriptionId = useId();
  const activeRun = useRef<AbortController | null>(null);
  const memberToken = useRef<string | null>(null);
  const mounted = useRef(false);
  const scope = useRef<string | null>(null);
  const attemptRef = useRef<CpuPreparationAttempt | null>(null);
  const actorScope = status?.actor_scope;
  const hasOpenAttempt = Boolean(attempt && !attempt.finalized);
  const sourceContext = useMemo(() => sourceTaskId && actorScope && !hasOpenAttempt
    ? { taskId: sourceTaskId, actorScope } : null, [sourceTaskId, actorScope, hasOpenAttempt]);
  const activeSourceContext = useRef(sourceContext);
  const displayedSource = sourcePreview?.context === sourceContext ? sourcePreview : null;
  const sourceInput = displayedSource?.input?.audio;
  const sourceDuration = displayedSource?.input?.sourceDuration;
  const canvas = displayedSource?.input?.canvas;
  const timeline = displayedSource?.input?.timeline;
  const pictureInput = displayedSource?.input?.picture;
  const currentDraft = preparationDraft?.taskId === sourceTaskId && preparationDraft?.actorScope === actorScope
    ? preparationDraft : null;
  const savedShape = attempt && (hasOpenAttempt || !sourceTaskId || !attempt.sourceTaskId
    || attempt.sourceTaskId === sourceTaskId) ? attempt.payload.shape : null;
  const savedRatio = savedShape && preparationRatio(savedShape.width_px, savedShape.height_px);
  const savedResolution = savedShape && String(Math.min(savedShape.width_px, savedShape.height_px));
  const canvasRatio = canvas && preparationRatio(canvas.width, canvas.height);
  const canvasResolution = canvas && Math.min(canvas.width, canvas.height);
  const exactCanvas = canvas && canvasRatio && (canvasResolution === 720 || canvasResolution === 1080)
    && preparationDimensions(canvasRatio, canvasResolution).every((size, index) => size === (index === 0 ? canvas.width : canvas.height));
  const ratio = (hasOpenAttempt ? savedRatio : currentDraft?.ratio ?? (exactCanvas ? canvasRatio : savedRatio)) ?? defaultSpec.ratio;
  const resolution = (hasOpenAttempt ? savedResolution : currentDraft?.resolution ?? (exactCanvas ? String(canvasResolution) : savedResolution)) ?? defaultSpec.resolution;
  const clips = hasOpenAttempt && savedShape ? String(savedShape.clip_count)
    : currentDraft?.clips ?? (timeline ? String(timeline.clips) : savedShape ? String(savedShape.clip_count) : defaultSpec.clips);
  const durationFloor = Math.max(sourceDuration ?? 0, timeline?.duration ?? 0);
  const duration = currentDraft?.duration ?? (timeline ? String(durationFloor)
    : savedShape ? String(savedShape.duration_seconds) : defaultSpec.duration);
  const requestedDuration = Number(durationDraft ?? duration);
  const needsLongerDuration = requestedDuration > 0 && requestedDuration < durationFloor;
  const preparationDuration = needsLongerDuration ? durationFloor : requestedDuration;
  const durationValue = hasOpenAttempt && attempt ? String(attempt.payload.shape.duration_seconds)
    : durationDraft ?? (needsLongerDuration ? String(durationFloor) : duration);
  const requiredLayers = Math.max(timeline?.layers ?? 0, pictureInput?.layers ?? 0);
  const savedLayerShape = hasOpenAttempt || !sourceTaskId ? savedShape : null;
  const overlays = hasOpenAttempt ? String(savedShape?.overlay_count ?? 0)
    : currentDraft?.overlays ?? String(timeline || pictureInput ? requiredLayers : savedLayerShape?.overlay_count ?? 0);
  const templates = hasOpenAttempt ? String(savedShape?.template_count ?? 0)
    : currentDraft?.templates ?? String(savedLayerShape?.template_count ?? 0);
  const audioInputs = audioInputsOverride ?? defaultSpec.audioInputs;
  const sourceLoading = Boolean(sourceContext && !displayedSource);

  function updatePreparation(values: Omit<PreparationDraft, 'taskId' | 'actorScope'>) {
    setPreparationDraft(current => ({
      ...(current?.taskId === sourceTaskId && current?.actorScope === actorScope ? current : null),
      taskId: sourceTaskId, actorScope, ...values,
    }));
  }

  useLayoutEffect(() => {
    activeSourceContext.current = sourceContext;
  }, [sourceContext]);

  useLayoutEffect(() => {
    setDurationDraft(null);
  }, [sourceTaskId, actorScope]);

  const rememberAttempt = useCallback((value: CpuPreparationAttempt | null) => {
    attemptRef.current = value;
    setAttempt(value);
  }, []);

  const syncMember = useCallback(() => {
    const token = readLocalMemberToken();
    if (token === memberToken.current) return;
    memberToken.current = token;
    activeRun.current?.abort();
    activeRun.current = null;
    const hadSavedSpecs = Boolean(attemptRef.current);
    scope.current = null;
    activeSourceContext.current = null;
    setStatus(null);
    setReceipt(null);
    rememberAttempt(null);
    setSourcePreview(null);
    setStorageError(false);
    setError('');
    setBusy(false);
    setMeasureMp4Cut(false);
    setPreparationDraft(null);
    setDurationDraft(null);
    if (hadSavedSpecs) {
      setFps(defaultSpec.fps); setAudioInputs(null);
      setNativeCommand(false);
    }
  }, [rememberAttempt]);

  useEffect(() => {
    if (!sourceContext) return;
    syncMember();
    if (activeSourceContext.current !== sourceContext || scope.current !== sourceContext.actorScope) return;
    let active = true;
    void readWorkPreparation(sourceContext.taskId).then(input => {
      if (!active) return;
      syncMember();
      if (activeSourceContext.current === sourceContext && scope.current === sourceContext.actorScope) {
        setSourcePreview({ context: sourceContext, input });
      }
    });
    return () => { active = false; };
  }, [sourceContext, sourceRefresh, syncMember]);

  const isCurrentRun = useCallback((signal: AbortSignal) => {
    if (!mounted.current || signal.aborted) return false;
    syncMember();
    return activeRun.current?.signal === signal;
  }, [syncMember]);

  const assertCurrentRun = useCallback((signal: AbortSignal) => {
    if (!isCurrentRun(signal)) throw new PreparationNotice('成员或页面已变化，这次准备的记录会保留。');
  }, [isCurrentRun]);

  const readCurrentAttempt = useCallback((actorScope: string) => {
    const saved = readCpuPreparationAttempt(actorScope);
    setStorageError(false);
    if (!isSameCpuPreparationAttempt(saved, attemptRef.current)) {
      rememberAttempt(saved);
      setReceipt(null);
      setMeasureMp4Cut(false);
      if (saved) {
        const shape = saved.payload.shape;
        setFps(String(shape.frame_rate));
        setDurationDraft(null);
        setAudioInputs(String(shape.audio_input_count));
        setNativeCommand(shape.native_command??false);
      }
    }
    return saved;
  }, [rememberAttempt]);

  const protectStoredAttempt = useCallback((actorScope: string) => {
    try {
      return readCurrentAttempt(actorScope);
    } catch {
      rememberAttempt(null);
      setReceipt(null);
      setStorageError(true);
      throw new PreparationNotice('暂时无法读取原准备。请重新打开此页核对，避免重复开始。');
    }
  }, [readCurrentAttempt, rememberAttempt]);

  const requireStoredAttempt = useCallback((actorScope: string, expected: CpuPreparationAttempt | null) => {
    if (!isSameCpuPreparationAttempt(protectStoredAttempt(actorScope), expected)) {
      throw new PreparationNotice('另一窗口已更新准备记录。请重新读取状态，核对当前准备。');
    }
  }, [protectStoredAttempt]);

  const run = useCallback(async (action: (signal: AbortSignal) => Promise<void>) => {
    syncMember();
    if (activeRun.current) return;
    const operation = new AbortController();
    activeRun.current = operation;
    setBusy(true);
    setError('');
    try { await action(operation.signal); }
    catch (cause) {
      if (isCurrentRun(operation.signal)) setError(cause instanceof PreparationNotice
        ? cause.message : '暂时无法确认本次操作的结果。请重新读取准备状态。');
    }
    finally {
      if (activeRun.current === operation) {
        activeRun.current = null;
        if (mounted.current) setBusy(false);
      }
    }
  }, [isCurrentRun, syncMember]);

  const currentStatus = useCallback(async (signal: AbortSignal, expected?: string) => {
    assertCurrentRun(signal);
    const current = await getDeviceResourceStatus().catch(cause => {
      if (cause instanceof ApiRequestError && cause.status === 403) {
        throw new PreparationNotice('当前成员不能读取设备状态。');
      }
      throw cause;
    });
    assertCurrentRun(signal);
    setStatus(current);
    if (scope.current !== current.actor_scope) {
      scope.current = current.actor_scope;
      setReceipt(null);
      setMeasureMp4Cut(false);
    }
    protectStoredAttempt(current.actor_scope);
    if (expected && current.actor_scope !== expected) {
      throw new PreparationNotice('当前账号、工作区或主机已变化；没有继续另一身份的准备。');
    }
    return current;
  }, [assertCurrentRun, protectStoredAttempt]);

  const refresh = useCallback(() => run(async signal => {
    await currentStatus(signal);
    assertCurrentRun(signal);
    const saved = attemptRef.current;
    if (saved?.workId) {
      const result = await getDevicePreparation(saved.workId, saved.scope);
      assertCurrentRun(signal);
      requireStoredAttempt(saved.scope, saved);
      setReceipt(result);
    }
  }), [assertCurrentRun, currentStatus, requireStoredAttempt, run]);

  useEffect(() => {
    mounted.current = true;
    memberToken.current = readLocalMemberToken();
    const onRefresh = () => { void refresh(); };
    const unsubscribe = subscribeLocalMemberTokenChanges(onRefresh);
    const onAttemptStorage = (event: StorageEvent) => {
      if (scope.current && event.key === cpuPreparationAttemptKey(scope.current)) onRefresh();
    };
    void refresh();
    window.addEventListener('focus', onRefresh);
    window.addEventListener('storage', onAttemptStorage);
    return () => {
      mounted.current = false;
      activeRun.current?.abort();
      activeRun.current = null;
      unsubscribe();
      window.removeEventListener('focus', onRefresh);
      window.removeEventListener('storage', onAttemptStorage);
    };
  }, [refresh]);

  useEffect(() => {
    if (!receipt || !active.has(receipt.state) || busy || error) return;
    const timer = window.setTimeout(() => { void refresh(); }, 1500);
    return () => window.clearTimeout(timer);
  }, [receipt, busy, error, refresh]);

  const submit = () => run(async signal => {
    const expected = attemptRef.current;
    const current = await currentStatus(signal, status?.actor_scope);
    assertCurrentRun(signal);
    if (!current.cpu_preparation_supported || !current.preparation_configured) return;
    requireStoredAttempt(current.actor_scope, expected);
    let original = expected;
    if (!original || original.finalized) {
      const verifyPreparationContext = () => {
        assertCurrentRun(signal);
        if (activeSourceContext.current !== sourceContext || scope.current !== current.actor_scope) {
          throw new PreparationNotice('当前作品或成员已变化，请核对后重新准备。');
        }
      };
      verifyPreparationContext();
      if (sourceLoading) return;
      const [width, height] = preparationDimensions(ratio, Number(resolution));
      const shape: CpuPreparationShape = { width_px: width, height_px: height, frame_rate: Number(fps),
        duration_seconds: preparationDuration, clip_count: Number(clips), audio_input_count: Number(audioInputs), sample_rate: 48000, channels: 2 };
      if (Object.values(shape).some(value => typeof value!=='number' || !Number.isFinite(value) || value <= 0)
          || !Number.isInteger(shape.clip_count) || !Number.isInteger(shape.audio_input_count)) {
        throw new PreparationNotice('请填写大于零的时长、镜头数量和声音数量，数量须为整数。');
      }
      const layerCount=Number(overlays),templateCount=Number(templates);
      if(!Number.isInteger(layerCount)||!Number.isInteger(templateCount)||templateCount<0||layerCount<templateCount)
        throw new PreparationNotice('请填写非负整数图层数，动画图层不能多于总图层。');
      if(layerCount)shape.overlay_count=layerCount;
      if(templateCount)shape.template_count=templateCount;
      if(nativeCommand)shape.native_command=true;
      if (measureMp4Cut) {
        if (shape.duration_seconds < 1) throw new PreparationNotice('MP4 截取测量需要至少 1 秒的处理时长。');
        shape.measure_mp4_cut = true;
      }
      if (sourceContext) {
        const input = await readWorkPreparation(sourceContext.taskId);
        verifyPreparationContext();
        if (!input || input.pictureUnreadable || (pictureInput && !input.picture)
            || (timeline && !input.timeline) || (canvas && !input.canvas)) {
          setSourcePreview({ context: sourceContext, input });
          throw new PreparationNotice('暂时无法核对本作品的准备要求，本次准备尚未开始。请重新读取状态后再试。');
        }
        if (input.picture?.version !== pictureInput?.version || input.picture?.layers !== pictureInput?.layers) {
          setSourcePreview({ context: sourceContext, input });
          throw new PreparationNotice(pictureInput ? '作品版本或所需的图文与字幕层数有变化，请核对后再开始。'
            : '已核对本作品需要的图文与字幕层数，请确认后再开始。');
        }
        if (input.timeline?.version !== timeline?.version || input.timeline?.clips !== timeline?.clips
            || input.timeline?.layers !== timeline?.layers || input.timeline?.duration !== timeline?.duration
            || input.canvas?.width !== canvas?.width || input.canvas?.height !== canvas?.height) {
          setSourcePreview({ context: sourceContext, input });
          throw new PreparationNotice('作品版本或制作规格已变化，请核对准备设置后再开始。');
        }
        if (input.timeline && shape.clip_count < input.timeline.clips) {
          throw new PreparationNotice(`本作品至少需要准备 ${input.timeline.clips} 个镜头，请调整镜头数量后再开始。`);
        }
        if (layerCount < requiredLayers) {
          throw new PreparationNotice(`本作品至少需要 ${requiredLayers} 层图文与字幕，请调整层数后再开始。`);
        }
        if (sourceInput && !input.audio) {
          setSourcePreview({ context: sourceContext, input });
          throw new PreparationNotice('暂时无法核对本作品的原声输入，本次准备尚未开始。请重新读取状态后再试。');
        }
        if (input.audio?.bytes !== sourceInput?.bytes || input.audio?.count !== sourceInput?.count
            || input.sourceDuration !== (sourceDuration ?? null)) {
          setSourcePreview({ context: sourceContext, input });
          throw new PreparationNotice('本作品的原声输入已变化，请检查准备设置后再开始。');
        }
        if (input.audio) {
          const required = Math.min(2, input.audio.count);
          if (shape.audio_input_count < required) {
            throw new PreparationNotice(`本作品至少需要 ${required} 路原声，请在「镜头、声音与图层」中调整声音路数。`);
          }
          shape.source_bytes = input.audio.bytes;
        }
      }
      assertCurrentRun(signal);
      original = { scope: current.actor_scope, submittedAt: new Date().toISOString(),
        ...(sourceContext ? { sourceTaskId: sourceContext.taskId } : {}),
        payload: { request_id: crypto.randomUUID(), kind: 'cpu', shape } };
      let recorded: boolean;
      try { recorded = await saveCpuPreparationAttempt(original, expected, signal); }
      catch { throw new PreparationNotice('无法保存准备记录，尚未开始。请检查磁盘空间和写入权限后重试。'); }
      assertCurrentRun(signal);
      if (!recorded) {
        requireStoredAttempt(original.scope, original);
        return;
      }
      rememberAttempt(original);
      setMeasureMp4Cut(false);
      setReceipt(null);
    }
    assertCurrentRun(signal);
    requireStoredAttempt(original.scope, original);
    // A known queue identity is always observed, never submitted again.
    if (original.workId) {
      const result = await getDevicePreparation(original.workId, original.scope);
      assertCurrentRun(signal);
      requireStoredAttempt(original.scope, original);
      setReceipt(result);
      return;
    }
    let result: DevicePreparationReceipt;
    try { result = await prepareCpuResources(original.payload, original.scope, signal); }
    catch (cause) {
      // This endpoint's 422 rejects the typed request before preparation runs.
      // Other failures can follow submission and must retain the fixed input.
      if (isCurrentRun(signal) && cause instanceof ApiRequestError && cause.status === 422) {
        const rejected = { ...original, inputRejected: true };
        await saveCpuPreparationAttempt(rejected, original, signal);
        assertCurrentRun(signal);
        requireStoredAttempt(original.scope, rejected);
        throw new PreparationNotice('所填条件未被接受。请调整准备设置后再试。');
      }
      throw cause;
    }
    assertCurrentRun(signal);
    const saved = { ...original, workId: result.id };
    await saveCpuPreparationAttempt(saved, original, signal);
    assertCurrentRun(signal);
    requireStoredAttempt(original.scope, saved);
    setReceipt(result);
  });

  const finalize = () => run(async signal => {
    if (!attempt?.workId) return;
    await currentStatus(signal, attempt.scope);
    assertCurrentRun(signal);
    requireStoredAttempt(attempt.scope, attempt);
    const result = await finalizeDevicePreparation(attempt.workId, attempt.scope, signal);
    assertCurrentRun(signal);
    if (result.id !== attempt.workId || result.normal_work_started !== false || !terminal.has(result.state)
        || typeof result.profile_published !== 'boolean' || result.state === 'done' && !result.profile_published) {
      throw new PreparationNotice('暂时无法确认是否启用。请重新读取准备状态。');
    }
    const saved = { ...attempt, finalized: true };
    await saveCpuPreparationAttempt(saved, attempt, signal);
    assertCurrentRun(signal);
    requireStoredAttempt(attempt.scope, saved);
    setReceipt(result);
    await currentStatus(signal, attempt.scope);
  });

  const correctInput = () => run(async signal => {
    if (!attempt?.inputRejected || attempt.workId) return;
    await currentStatus(signal, attempt.scope);
    assertCurrentRun(signal);
    requireStoredAttempt(attempt.scope, attempt);
    const cleared = await clearCpuPreparationAttempt(attempt, signal);
    assertCurrentRun(signal);
    requireStoredAttempt(attempt.scope, null);
    if (!cleared) return;
    const shape = attempt.payload.shape;
    setDurationDraft(null);
    setMeasureMp4Cut(shape.measure_mp4_cut === true);
    if (attempt.sourceTaskId === sourceTaskId) {
      updatePreparation({ ratio: preparationRatio(shape.width_px, shape.height_px),
        resolution: String(Math.min(shape.width_px, shape.height_px)), duration: String(shape.duration_seconds),
        clips: String(shape.clip_count), overlays: String(shape.overlay_count ?? 0), templates: String(shape.template_count ?? 0) });
    }
    rememberAttempt(null);
    setReceipt(null);
  });

  const locked = Boolean(attempt && !attempt.finalized) || busy || !status?.cpu_preparation_supported || !status.preparation_configured || storageError;
  const recorded = status?.profile_status === 'available' && ['cpu_render', 'cpu_audio'].every(item => status.available_operations.includes(item));
  const profileLabel = !status ? error ? '暂时无法读取本机准备状态' : '正在读取本机准备状态' : recorded ? '基础媒体准备已记录'
    : status.profile_status === 'invalid' ? '本机需要重新准备' : status.profile_status === 'available' ? '本机已完成其他准备，仍需准备基础媒体' : '基础媒体尚未准备';
  const closed = attempt?.finalized;
  const cutRequested = attempt?.payload.shape.measure_mp4_cut === true;
  const measureCutChecked = attempt && !closed ? cutRequested : measureMp4Cut;
  const cutDurationTooShort = !locked && measureCutChecked && preparationDuration < 1;
  const cutMeasurementRecorded = cutRequested && receipt?.state === 'done' && receipt.mp4_cut_measurement === 'recorded'
    && receipt.id === attempt?.workId && /^[0-9a-f]{32}$/.test(receipt.id);
  const cutMeasurementMessage = cutMeasurementRecorded ? 'MP4 截取测量已记录。'
    : receipt?.mp4_cut_measurement === 'not_requested' ? '本次准备不包含 MP4 截取。'
    : cutRequested && (receipt?.state === 'failed' || receipt?.state === 'cancelled') ? '本次未完成 MP4 截取测量。'
    : cutRequested && (!receipt || active.has(receipt.state)) ? '本次包含 MP4 截取测量，请等待设备完成。'
    : receipt ? '暂时无法确认本次是否完成了 MP4 截取测量。' : null;

  return <section className={styles.panel} aria-label="基础媒体准备">
    <header className={styles.header}><div><h3>基础媒体准备</h3><span className={recorded ? styles.ready : styles.secondary}>{profileLabel}</span></div><IconButton label="重新读取状态" disabled={busy} onClick={() => {
      setSourcePreview(null);
      setSourceRefresh(value => value + 1);
      void refresh();
    }}><RefreshCw/></IconButton></header>
    <p className={styles.secondary}>检查本机画面与音频处理能力。启用后，等待设备的已授权制作可能自动继续。配音模型另行检查。</p>
    {status?.production_blocker && <p role="status">本机暂不能开始制作。请先查看运行情况，再重新读取准备状态。</p>}
    {status && !status.preparation_configured ? <p>请从桌面应用打开设置，绑定本机设备配置后再准备。</p>
      : status && !status.cpu_preparation_supported ? <p>当前系统尚不支持基础媒体准备；请使用已适配的 macOS 桌面版本。</p> : null}
    <fieldset className={styles.fields} disabled={locked}>
      <legend>本次准备的画面与时长</legend>
      <label><span>画面比例</span><AppSelect aria-label="画面比例" value={ratio}
        onValueChange={value => { if (value) updatePreparation({ ratio: value }); }}>
        <AppSelectOption value="9:16">竖屏 9:16</AppSelectOption><AppSelectOption value="16:9">横屏 16:9</AppSelectOption><AppSelectOption value="1:1">方形 1:1</AppSelectOption>
      </AppSelect></label>
      <label><span>分辨率</span><AppSelect aria-label="分辨率" value={resolution}
        onValueChange={value => { if (value) updatePreparation({ resolution: value }); }}>
        <AppSelectOption value="720">720p 预览</AppSelectOption><AppSelectOption value="1080">1080p 成片</AppSelectOption>
      </AppSelect></label>
      <label><span>帧率</span><AppSelect aria-label="帧率" value={fps} onValueChange={setFps}>
        <AppSelectOption value="24">24 帧/秒</AppSelectOption><AppSelectOption value="25">25 帧/秒</AppSelectOption><AppSelectOption value="30">30 帧/秒</AppSelectOption>
      </AppSelect></label>
      <label><span>处理时长（秒）</span><input aria-label="处理时长（秒）" type="number"
        min={Math.max(durationFloor, measureCutChecked ? 1 : 0)} step="any" value={durationValue}
        onChange={event => setDurationDraft(event.target.value)} onBlur={() => {
          if (durationDraft !== null) {
            updatePreparation({ duration: durationDraft });
            setDurationDraft(null);
          }
        }}/></label>
    </fieldset>
    <details className={styles.workload}>
      <summary>镜头、声音与图层<span>{clips} 个镜头 · {audioInputs} 路声音 · {overlays} 层图文{Number(templates) ? ` · ${templates} 层动画` : ''}{nativeCommand ? ' · 程序化制作' : ''}</span></summary>
      <fieldset className={styles.fields} disabled={locked}><legend>按作品的实际复杂度准备</legend>
      <label><span>镜头数量</span><input aria-label="镜头数量" type="number" min={timeline?.clips ?? 1} step="1" value={clips} onChange={event => updatePreparation({ clips: event.target.value })}/></label>
      <label><span>同时使用的声音</span><input aria-label="同时使用的声音" type="number" min="1" step="1" value={audioInputs} onChange={event => setAudioInputs(event.target.value)}/></label>
      <label><span>图文与字幕总层数</span><input aria-label="图文与字幕总层数" type="number" min={requiredLayers} step="1" value={overlays} onChange={e => updatePreparation({ overlays: e.target.value })}/></label>
      <label><span>其中的动画模板层数</span><input aria-label="动画模板层数" type="number" min="0" step="1" value={templates} onChange={e => updatePreparation({ templates: e.target.value })}/></label>
      <label className={styles.nativeChoice}><input type="checkbox" checked={nativeCommand} onChange={e=>setNativeCommand(e.target.checked)}/>同时准备程序化制作</label>
      </fieldset>
    </details>
    <div>
      <label className={styles.measurementChoice}>
        <input type="checkbox" checked={measureCutChecked} disabled={locked} aria-describedby={cutDescriptionId}
          onChange={event => setMeasureMp4Cut(event.target.checked)} />
        同时测量 MP4 截取
      </label>
      <p id={cutDescriptionId} className={styles.secondary}>开始准备时使用合成的 30 帧/秒样片测量截取能力。处理时长至少 1 秒。</p>
      {cutDurationTooShort ? <p className={styles.error}>请将处理时长设为至少 1 秒。</p> : null}
    </div>
    <p className={styles.secondary}>音频使用 48 kHz 立体声。本次准备覆盖上述画面和声音条件。</p>
    {sourceContext ? <p className={styles.secondary} role="status">
      {sourceLoading ? '正在核对本作品的准备要求。'
        : sourceInput ? `本作品已核实的原声输入 ${sourceInput.bytes.toLocaleString('zh-CN')} 字节，共 ${sourceInput.count} 路。${sourceInput.count > 2 ? '至少准备 2 路，可分批混音。' : ''}`
        : !displayedSource?.input ? '暂未核实本作品的原声输入大小和准备要求，请重新读取状态。'
        : displayedSource.input.hasAudioInput || (!pictureInput && !displayedSource.input.pictureUnreadable)
          ? '暂未核实本作品的原声输入大小，可使用你填写的条件准备。' : null}
      {pictureInput ? <span> 本作品需要准备 {pictureInput.layers} 层图文与字幕。</span> : null}
      {canvas ? <span> 制作画幅 {canvas.width} × {canvas.height} 像素。{!exactCanvas ? '当前准备选项没有这个尺寸，请手动核对画幅和分辨率。' : ''}</span> : null}
      {timeline ? <span> 当前剪辑 {timeline.duration} 秒、{timeline.clips} 个镜头、{timeline.layers} 层图文与字幕。</span>
        : displayedSource?.input ? <span> 未核实剪辑规格，未带入的项目使用通用设置，请核对后再准备。</span> : null}
      {sourceDuration != null ? <span> 最长原声原片 {sourceDuration} 秒，按至少这个时长准备。</span> : null}
      {displayedSource?.input?.pictureUnreadable ? <span> 暂时无法核对本作品的图文与字幕层数，请重新读取状态。</span> : null}
    </p> : null}
    {attempt && !closed ? <p role="status">{attempt.inputRejected ? '准备还未开始。请调整准备设置后再试。' : receipt ? receiptLabel(receipt) : '暂时无法确认设备是否已开始。继续时会沿用这次准备的设置。'}</p> : null}
    {closed ? <p role="status">{receipt?.state === 'done' ? '设备准备已启用。请回到作品查看制作进度。' : '这次准备已结束。需要时可以重新准备。'}</p> : null}
    {cutMeasurementMessage ? <p role="status">{cutMeasurementMessage}</p> : null}
    {cutMeasurementRecorded ? <p className={styles.secondary}>回到原片截取，按发起时间选择准备记录。保存时会复核素材、区间和设备条件。</p> : null}
    {receipt?.state === 'failed' && !closed ? <div role="alert">
      <p className={styles.error}>{receipt.failure_code === 'device_preparation_sampling_incomplete'
        ? '本次未完成所需测量，未启用新的准备结果。' : '本次准备未完成。'}</p>
      <p>请先确认结束这次准备，再按需要重新准备。</p>
    </div> : null}
    <div className={styles.actions}>
      {attempt?.workId && receipt && terminal.has(receipt.state) && !closed ? <Button type="button" disabled={busy} onClick={() => void finalize()}>{busy ? '正在核验…' : receipt.state === 'done' ? '核验并启用' : '确认结束'}</Button>
        : <Button type="button" disabled={busy || !status?.cpu_preparation_supported || !status.preparation_configured || storageError || cutDurationTooShort || sourceLoading} onClick={() => void (attempt?.inputRejected ? correctInput() : submit())}>
          {busy ? '正在处理…' : attempt && !closed ? attempt.inputRejected ? '调整准备设置' : attempt.workId ? '更新准备进度' : '继续这次准备' : recorded || closed ? '重新准备基础媒体' : '开始准备基础媒体'}
        </Button>}
    </div>
    {error ? <p role="alert" className={styles.error}>{error}</p> : null}
    {attempt ? <details className={styles.details}><summary>本次准备记录</summary>
      <p>{formatCpuPreparationTime(attempt.submittedAt)} · 设置中的基础媒体准备</p>
      <p>本次设置：{attempt.payload.shape.width_px} × {attempt.payload.shape.height_px} · {attempt.payload.shape.frame_rate} 帧/秒 · {attempt.payload.shape.duration_seconds} 秒 · {attempt.payload.shape.clip_count} 个镜头 · {attempt.payload.shape.audio_input_count} 路声音</p>
      {attempt.payload.shape.source_bytes !== undefined ? <p>原声输入下限 {attempt.payload.shape.source_bytes.toLocaleString('zh-CN')} 字节。</p> : null}
      {cutRequested ? <p>MP4 截取使用合成样片测量。上方为填写的准备设置，保存时还会核对实测范围。</p> : null}
    </details> : null}
  </section>;
}
