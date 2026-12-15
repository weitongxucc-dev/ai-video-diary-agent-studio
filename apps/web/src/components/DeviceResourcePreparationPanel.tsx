"use client";

import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { AppSelect, AppSelectOption } from './AppSelect';
import {
  finalizeDevicePreparation, getDevicePreparation, getDeviceResourceStatus, prepareCpuResources,
  type CpuPreparationRequest, type CpuPreparationShape, type DevicePreparationReceipt,
  type DeviceResourceStatus,
} from '@/lib/api/device-preparation';
import { previewCreationExecution } from '@/lib/api/creation-tasks';
import { Button } from './ui/button';
import { IconButton } from './ui/icon-button';
import { RefreshCw } from 'lucide-react';
import styles from './DeviceResourcePreparationPanel.module.css';
import { ApiRequestError } from '@/lib/api/transport';
import { readLocalMemberToken, subscribeLocalMemberTokenChanges } from '@/lib/local-member-auth';

type Attempt = { scope: string; payload: CpuPreparationRequest; workId?: string; finalized?: boolean; inputRejected?: boolean };
type SourceContext = { taskId: string; actorScope: string };
const storageKey = (scope: string) => `yaohe:cpu-preparation:v1:${scope}`;
const terminal = new Set(['done', 'failed', 'cancelled']);
const active = new Set(['waiting', 'blocked', 'granted', 'yield_requested']);
const shapeKeys = ['width_px', 'height_px', 'frame_rate', 'duration_seconds', 'clip_count', 'audio_input_count', 'sample_rate', 'channels'];
const defaultSpec = { ratio: '9:16', resolution: '1080', fps: '30', duration: '30', clips: '6', audioInputs: '2' };

function isSourceBytes(value: number): boolean {
  return Number.isSafeInteger(value) && value > 0;
}

type SourceInput = { bytes: number; count: number };

async function readSourceInput(taskId: string): Promise<SourceInput | null> {
  try {
    const preview = await previewCreationExecution(taskId);
    const input = preview.source_audio_input;
    return preview.task_id === taskId && input?.source_bytes != null && isSourceBytes(input.source_bytes)
      && input.input_count != null && Number.isSafeInteger(input.input_count) && input.input_count > 0
      ? { bytes: input.source_bytes, count: input.input_count } : null;
  } catch {
    // Preparation without a verified source can still use manual specifications.
    return null;
  }
}

function readAttempt(scope: string): Attempt | null {
  const raw = localStorage.getItem(storageKey(scope));
  if (!raw) return null;
  const value = JSON.parse(raw) as Attempt;
  if (value.scope !== scope || value.payload?.kind !== 'cpu'
      || !/^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value.payload.request_id)
      || !value.payload.shape || Object.keys(value.payload.shape).some(key=>![...shapeKeys,'source_bytes','overlay_count','template_count','native_command','measure_mp4_cut'].includes(key))
      || value.payload.shape.source_bytes !== undefined && !isSourceBytes(value.payload.shape.source_bytes)
      || ['overlay_count','template_count'].some(key=>{
        const count=value.payload.shape[key as 'overlay_count'|'template_count'];
        return count!==undefined&&(!Number.isInteger(count)||count<0);
      })
      || (value.payload.shape.template_count??0)>(value.payload.shape.overlay_count??0)
      || value.payload.shape.native_command!==undefined&&typeof value.payload.shape.native_command!=='boolean'
      || value.payload.shape.measure_mp4_cut!==undefined&&typeof value.payload.shape.measure_mp4_cut!=='boolean'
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

function saveAttempt(attempt: Attempt) {
  // Persist before submitting: losing a response must never generate a new UUID.
  localStorage.setItem(storageKey(attempt.scope), JSON.stringify(attempt));
}

function failureDetail(error: unknown): string {
  if (!(error instanceof Error)) return '无法读取本机服务的回复。';
  try {
    const value = JSON.parse(error.message) as { detail?: unknown };
    return typeof value.detail === 'string' ? value.detail : error.message;
  } catch { return error.message; }
}

function receiptLabel(receipt: DevicePreparationReceipt): string {
  return ({ waiting: '已排队，等待设备', blocked: '正在等待准备条件', granted: '正在准备基础媒体能力',
    yield_requested: '正在等待安全停止', done: '准备已完成，等待核验启用', failed: '本次准备未完成',
    cancelled: '本次准备已取消' } as Record<string, string>)[receipt.state] ?? '原准备结果尚不能确认';
}

export function DeviceResourcePreparationPanel({ sourceTaskId }: { sourceTaskId?: string } = {}) {
  const [status, setStatus] = useState<DeviceResourceStatus | null>(null);
  const [attempt, setAttempt] = useState<Attempt | null>(null);
  const [receipt, setReceipt] = useState<DevicePreparationReceipt | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [storageError, setStorageError] = useState(false);
  const [ratio, setRatio] = useState(defaultSpec.ratio);
  const [resolution, setResolution] = useState(defaultSpec.resolution);
  const [fps, setFps] = useState(defaultSpec.fps);
  const [duration, setDuration] = useState(defaultSpec.duration);
  const [clips, setClips] = useState(defaultSpec.clips);
  const [audioInputsOverride, setAudioInputs] = useState<string | null>(null);
  const [overlays,setOverlays]=useState('0'),[templates,setTemplates]=useState('0');
  const [nativeCommand,setNativeCommand]=useState(false);
  const [measureMp4Cut, setMeasureMp4Cut] = useState(false);
  const [copyFeedback, setCopyFeedback] = useState<{ id: string; message: string } | null>(null);
  const [sourcePreview, setSourcePreview] = useState<{ context: SourceContext; input: SourceInput | null } | null>(null);
  const [sourceRefresh, setSourceRefresh] = useState(0);
  const cutDescriptionId = useId();
  const activeRun = useRef<AbortController | null>(null);
  const memberToken = useRef<string | null>(null);
  const mounted = useRef(false);
  const scope = useRef<string | null>(null);
  const attemptRef = useRef<Attempt | null>(null);
  const actorScope = status?.actor_scope;
  const hasOpenAttempt = Boolean(attempt && !attempt.finalized);
  const sourceContext = useMemo(() => sourceTaskId && actorScope && !hasOpenAttempt
    ? { taskId: sourceTaskId, actorScope } : null, [sourceTaskId, actorScope, hasOpenAttempt]);
  const activeSourceContext = useRef(sourceContext);
  const displayedSource = sourcePreview?.context === sourceContext ? sourcePreview : null;
  const sourceInput = displayedSource?.input;
  const audioInputs = audioInputsOverride ?? defaultSpec.audioInputs;
  const sourceLoading = Boolean(sourceContext && !displayedSource);

  useLayoutEffect(() => {
    activeSourceContext.current = sourceContext;
  }, [sourceContext]);

  const rememberAttempt = useCallback((value: Attempt | null) => {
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
    setCopyFeedback(null);
    if (hadSavedSpecs) {
      setRatio(defaultSpec.ratio); setResolution(defaultSpec.resolution); setFps(defaultSpec.fps);
      setDuration(defaultSpec.duration); setClips(defaultSpec.clips); setAudioInputs(null);
      setOverlays('0'); setTemplates('0'); setNativeCommand(false);
    }
  }, [rememberAttempt]);

  useEffect(() => {
    if (!sourceContext) return;
    syncMember();
    if (activeSourceContext.current !== sourceContext || scope.current !== sourceContext.actorScope) return;
    let active = true;
    void readSourceInput(sourceContext.taskId).then(input => {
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
    if (!isCurrentRun(signal)) throw new Error('当前成员或设置页已变化，原请求保留。');
  }, [isCurrentRun]);

  const adoptStatus = useCallback((current: DeviceResourceStatus) => {
    setStatus(current);
    if (scope.current !== current.actor_scope) {
      scope.current = current.actor_scope;
      setReceipt(null);
      setMeasureMp4Cut(false);
      setStorageError(false);
      try {
        const saved = readAttempt(current.actor_scope);
        rememberAttempt(saved);
        if (saved) {
          const shape = saved.payload.shape;
          setRatio(shape.width_px === shape.height_px ? '1:1' : shape.width_px < shape.height_px ? '9:16' : '16:9');
          setResolution(String(Math.min(shape.width_px, shape.height_px)));
          setFps(String(shape.frame_rate)); setDuration(String(shape.duration_seconds));
          setClips(String(shape.clip_count)); setAudioInputs(String(shape.audio_input_count));
          setOverlays(String(shape.overlay_count??0));
          setTemplates(String(shape.template_count??0));
          setNativeCommand(shape.native_command??false);
        }
      }
      catch (cause) { rememberAttempt(null); setStorageError(true); setError(failureDetail(cause)); }
    }
  }, [rememberAttempt]);

  const run = useCallback(async (action: (signal: AbortSignal) => Promise<void>) => {
    syncMember();
    if (activeRun.current) return;
    const operation = new AbortController();
    activeRun.current = operation;
    setBusy(true);
    setError('');
    try { await action(operation.signal); }
    catch (cause) { if (isCurrentRun(operation.signal)) setError(failureDetail(cause)); }
    finally {
      if (activeRun.current === operation) {
        activeRun.current = null;
        if (mounted.current) setBusy(false);
      }
    }
  }, [isCurrentRun, syncMember]);

  const currentStatus = useCallback(async (signal: AbortSignal, expected?: string) => {
    assertCurrentRun(signal);
    const current = await getDeviceResourceStatus();
    assertCurrentRun(signal);
    adoptStatus(current);
    if (expected && current.actor_scope !== expected) {
      throw new Error('当前账号、工作区或主机已变化；没有继续另一身份的准备。');
    }
    return current;
  }, [adoptStatus, assertCurrentRun]);

  const refresh = useCallback(() => run(async signal => {
    await currentStatus(signal);
    assertCurrentRun(signal);
    const saved = attemptRef.current;
    if (saved?.workId) {
      const result = await getDevicePreparation(saved.workId, saved.scope);
      if (isCurrentRun(signal) && scope.current === saved.scope) setReceipt(result);
    }
  }), [assertCurrentRun, currentStatus, isCurrentRun, run]);

  useEffect(() => {
    mounted.current = true;
    memberToken.current = readLocalMemberToken();
    const onRefresh = () => { void refresh(); };
    const unsubscribe = subscribeLocalMemberTokenChanges(onRefresh);
    const onAttemptStorage = (event: StorageEvent) => {
      if (scope.current && event.key === storageKey(scope.current)) onRefresh();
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
    const current = await currentStatus(signal, status?.actor_scope);
    assertCurrentRun(signal);
    if (!current.cpu_preparation_supported || !current.preparation_configured || storageError) return;
    let original = attemptRef.current;
    if (!original || original.finalized) {
      const verifyPreparationContext = () => {
        assertCurrentRun(signal);
        if (activeSourceContext.current !== sourceContext || scope.current !== current.actor_scope) {
          throw new Error('当前作品或成员已变化，请核对后重新准备。');
        }
      };
      verifyPreparationContext();
      if (sourceLoading) return;
      const short = Number(resolution), long = Math.round(short * 16 / 9);
      const dimensions = ratio === '1:1' ? [short, short] : ratio === '9:16' ? [short, long] : [long, short];
      const shape: CpuPreparationShape = { width_px: dimensions[0], height_px: dimensions[1], frame_rate: Number(fps),
        duration_seconds: Number(duration), clip_count: Number(clips), audio_input_count: Number(audioInputs), sample_rate: 48000, channels: 2 };
      if (Object.values(shape).some(value => typeof value!=='number' || !Number.isFinite(value) || value <= 0)
          || !Number.isInteger(shape.clip_count) || !Number.isInteger(shape.audio_input_count)) {
        throw new Error('请填写大于零的时长、镜头数量和声音数量，数量须为整数。');
      }
      const layerCount=Number(overlays),templateCount=Number(templates);
      if(!Number.isInteger(layerCount)||!Number.isInteger(templateCount)||templateCount<0||layerCount<templateCount)
        throw new Error('请填写非负整数图层数，动画图层不能多于总图层。');
      if(layerCount)shape.overlay_count=layerCount;
      if(templateCount)shape.template_count=templateCount;
      if(nativeCommand)shape.native_command=true;
      if (measureMp4Cut) {
        if (shape.duration_seconds < 1) throw new Error('MP4 截取测量需要至少 1 秒的处理时长。');
        shape.measure_mp4_cut = true;
      }
      if (sourceContext) {
        const input = await readSourceInput(sourceContext.taskId);
        verifyPreparationContext();
        if (input?.bytes !== displayedSource?.input?.bytes || input?.count !== displayedSource?.input?.count) {
          setSourcePreview({ context: sourceContext, input });
          throw new Error('本作品的原声输入已变化，请核对当前规格后再开始准备。');
        }
        if (input) {
          const required = Math.min(2, input.count);
          if (shape.audio_input_count < required) {
            throw new Error(`本作品至少需要 ${required} 路原声，请在「工作负载」中调整声音路数。`);
          }
          shape.source_bytes = input.bytes;
        }
      }
      assertCurrentRun(signal);
      original = { scope: current.actor_scope, payload: { request_id: crypto.randomUUID(), kind: 'cpu', shape } };
      try { saveAttempt(original); }
      catch { throw new Error('无法保存原准备记录，尚未发送请求。请恢复应用存储后重试。'); }
      rememberAttempt(original);
      setMeasureMp4Cut(false);
      setReceipt(null);
    }
    assertCurrentRun(signal);
    // A known queue identity is always observed, never submitted again.
    if (original.workId) {
      const result = await getDevicePreparation(original.workId, original.scope);
      if (isCurrentRun(signal) && scope.current === original.scope) setReceipt(result);
      return;
    }
    let result: DevicePreparationReceipt;
    try { result = await prepareCpuResources(original.payload, original.scope, signal); }
    catch (cause) {
      // This endpoint's 422 rejects the typed request before preparation runs.
      // Other failures can follow submission and must retain the fixed input.
      if (isCurrentRun(signal) && cause instanceof ApiRequestError && cause.status === 422) {
        const rejected = { ...original, inputRejected: true };
        saveAttempt(rejected);
        rememberAttempt(rejected);
      }
      throw cause;
    }
    assertCurrentRun(signal);
    const saved = { ...original, workId: result.id };
    rememberAttempt(saved);
    setReceipt(result);
    saveAttempt(saved);
  });

  const finalize = () => run(async signal => {
    if (!attempt?.workId) return;
    await currentStatus(signal, attempt.scope);
    assertCurrentRun(signal);
    const result = await finalizeDevicePreparation(attempt.workId, attempt.scope, signal);
    assertCurrentRun(signal);
    if (result.id !== attempt.workId || result.normal_work_started !== false || !terminal.has(result.state)
        || typeof result.profile_published !== 'boolean' || result.state === 'done' && !result.profile_published) {
      throw new Error('尚未取得有效的核验启用回执，原请求保留。');
    }
    const saved = { ...attempt, finalized: true };
    saveAttempt(saved);
    rememberAttempt(saved);
    setReceipt(result);
    await currentStatus(signal, attempt.scope);
  });

  const correctInput = () => run(async signal => {
    if (!attempt?.inputRejected || attempt.workId) return;
    await currentStatus(signal, attempt.scope);
    assertCurrentRun(signal);
    localStorage.removeItem(storageKey(attempt.scope));
    setMeasureMp4Cut(attempt.payload.shape.measure_mp4_cut === true);
    rememberAttempt(null);
    setReceipt(null);
  });

  const locked = Boolean(attempt && !attempt.finalized) || busy || !status?.cpu_preparation_supported || !status.preparation_configured || storageError;
  const recorded = status?.profile_status === 'available' && ['cpu_render', 'cpu_audio'].every(item => status.available_operations.includes(item));
  const profileLabel = !status ? error ? '暂时无法读取资源档' : '正在读取资源档' : recorded ? '基础媒体准备已记录'
    : status.profile_status === 'invalid' ? '资源档需要重新准备' : status.profile_status === 'available' ? '资源档已就绪，基础媒体仍需准备' : '基础媒体尚未准备';
  const closed = attempt?.finalized;
  const cutRequested = attempt?.payload.shape.measure_mp4_cut === true;
  const measureCutChecked = attempt && !closed ? cutRequested : measureMp4Cut;
  const cutDurationTooShort = !locked && measureCutChecked && Number(duration) < 1;
  const cutReceiptId = receipt?.state === 'done' && receipt.mp4_cut_measurement === 'recorded'
    && receipt.id === attempt?.workId && /^[0-9a-f]{32}$/.test(receipt.id) ? receipt.id : null;
  const cutMeasurementMessage = cutReceiptId ? 'MP4 截取测量已记录。'
    : receipt?.mp4_cut_measurement === 'not_requested' ? '本次未请求 MP4 截取测量。'
    : cutRequested && (receipt?.state === 'failed' || receipt?.state === 'cancelled') ? '本次未取得 MP4 截取测量回执。'
    : cutRequested && (!receipt || active.has(receipt.state)) ? '本次包含 MP4 截取测量，等待原准备回执。'
    : receipt ? 'MP4 截取测量回执状态未知。' : null;

  const copyCutReceipt = async (id: string) => {
    try {
      await navigator.clipboard.writeText(id);
      setCopyFeedback({ id, message: '已复制截取准备回执编号。' });
    } catch {
      setCopyFeedback({ id, message: '复制未成功，可以手动选择并复制编号。' });
    }
  };

  return <section className={styles.panel} aria-label="基础媒体准备">
    <header className={styles.header}><div><h3>基础媒体准备</h3><span className={recorded ? styles.ready : styles.secondary}>{profileLabel}</span></div><IconButton label="重新读取状态" disabled={busy} onClick={() => {
      setSourcePreview(null);
      setSourceRefresh(value => value + 1);
      void refresh();
    }}><RefreshCw/></IconButton></header>
    <p className={styles.secondary}>检查本机画面与音频处理能力。启用后，等待设备的已授权制作可能自动继续。配音模型另行检查。</p>
    {status?.production_blocker && <p role="status">{status.production_blocker}</p>}
    {status && !status.preparation_configured ? <p>请从桌面应用打开设置，绑定本机设备配置后再准备。</p>
      : status && !status.cpu_preparation_supported ? <p>当前系统尚不支持基础媒体准备；请使用已适配的 macOS 桌面版本。</p> : null}
    <fieldset className={styles.fields} disabled={locked}>
      <legend>本次准备的视频规格</legend>
      <label><span>画面比例</span><AppSelect aria-label="画面比例" value={ratio} onValueChange={setRatio}>
        <AppSelectOption value="9:16">竖屏 9:16</AppSelectOption><AppSelectOption value="16:9">横屏 16:9</AppSelectOption><AppSelectOption value="1:1">方形 1:1</AppSelectOption>
      </AppSelect></label>
      <label><span>分辨率</span><AppSelect aria-label="分辨率" value={resolution} onValueChange={setResolution}>
        <AppSelectOption value="720">720p 预览</AppSelectOption><AppSelectOption value="1080">1080p 成片</AppSelectOption>
      </AppSelect></label>
      <label><span>帧率</span><AppSelect aria-label="帧率" value={fps} onValueChange={setFps}>
        <AppSelectOption value="24">24 帧/秒</AppSelectOption><AppSelectOption value="25">25 帧/秒</AppSelectOption><AppSelectOption value="30">30 帧/秒</AppSelectOption>
      </AppSelect></label>
      <label><span>处理时长（秒）</span><input aria-label="处理时长（秒）" type="number" min={measureCutChecked ? 1 : 0} step="any" value={duration} onChange={event => setDuration(event.target.value)}/></label>
    </fieldset>
    <details className={styles.workload}>
      <summary>工作负载<span>{clips} 个镜头 · {audioInputs} 路声音 · {overlays} 层图文{Number(templates) ? ` · ${templates} 层动画` : ''}{nativeCommand ? ' · 程序化制作' : ''}</span></summary>
      <fieldset className={styles.fields} disabled={locked}><legend>按作品的实际复杂度准备</legend>
      <label><span>镜头数量</span><input aria-label="镜头数量" type="number" min="1" step="1" value={clips} onChange={event => setClips(event.target.value)}/></label>
      <label><span>同时使用的声音</span><input aria-label="同时使用的声音" type="number" min="1" step="1" value={audioInputs} onChange={event => setAudioInputs(event.target.value)}/></label>
      <label><span>图文与字幕总层数</span><input aria-label="图文与字幕总层数" type="number" min="0" step="1" value={overlays} onChange={e=>setOverlays(e.target.value)}/></label>
      <label><span>其中的动画模板层数</span><input aria-label="动画模板层数" type="number" min="0" step="1" value={templates} onChange={e=>setTemplates(e.target.value)}/></label>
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
    <p className={styles.secondary}>音频使用 48 kHz 立体声。准备结果只记录所选规格的条件，不代表整条视频制作已通过。</p>
    {sourceContext ? <p className={styles.secondary} role="status">
      {sourceLoading ? '正在核实本作品的原声输入大小。' : !sourceInput
        ? '暂未核实本作品的原声输入大小，可按手动规格准备。'
        : `本作品已核实的原声输入 ${sourceInput.bytes.toLocaleString('zh-CN')} 字节，共 ${sourceInput.count} 路。${sourceInput.count > 2 ? '至少准备 2 路，可分批混音。' : ''}`}
    </p> : null}
    {attempt && !closed ? <p role="status">{attempt.inputRejected ? '输入尚未被接受，未开始准备。请修改规格后再提交。' : receipt ? receiptLabel(receipt) : '尚未取得原请求的队列回执，请沿原输入继续核对。'}</p> : null}
    {closed ? <p role="status">{receipt?.state === 'done' ? '设备准备已启用。请回到作品查看制作进度。' : '原准备已收束，资源档是否可用以当前读取结果为准。'}</p> : null}
    {cutMeasurementMessage ? <p role="status">{cutMeasurementMessage}</p> : null}
    {cutReceiptId ? <div className={styles.cutReceipt}>
      <p>截取准备回执编号 <code>{cutReceiptId}</code></p>
      <p className={styles.secondary}>提交截取时会核对素材、区间和当前设备条件。</p>
      <Button type="button" variant="outline" onClick={() => void copyCutReceipt(cutReceiptId)}>复制截取准备回执编号</Button>
      <p role="status">{copyFeedback?.id === cutReceiptId ? copyFeedback.message : null}</p>
    </div> : null}
    {receipt?.state === 'failed' && receipt.failure_reason ? <div role="alert">
      <p className={styles.error}>{receipt.failure_reason}</p>
      {receipt.repair_action ? <p>{receipt.repair_action}</p> : null}
    </div> : null}
    <div className={styles.actions}>
      {attempt?.workId && receipt && terminal.has(receipt.state) && !closed ? <Button type="button" disabled={busy} onClick={() => void finalize()}>{busy ? '正在核验…' : receipt.state === 'done' ? '核验并启用' : '收束原准备'}</Button>
        : <Button type="button" disabled={busy || !status?.cpu_preparation_supported || !status.preparation_configured || storageError || cutDurationTooShort || sourceLoading} onClick={() => void (attempt?.inputRejected ? correctInput() : submit())}>
          {busy ? '正在处理…' : attempt && !closed ? attempt.inputRejected ? '修改准备规格' : attempt.workId ? '刷新原准备进度' : '继续核对原请求' : recorded || closed ? '重新准备基础媒体' : '开始准备基础媒体'}
        </Button>}
    </div>
    {error ? <div role="alert"><p className={styles.error}>本次操作未完成，原准备记录保留。</p><details className={styles.details}><summary>原因与处理</summary><p>{error}</p></details></div> : null}
    {attempt ? <details className={styles.details}><summary>本次准备记录</summary>
      <p>规格：{attempt.payload.shape.width_px} × {attempt.payload.shape.height_px} · {attempt.payload.shape.frame_rate} 帧/秒 · {attempt.payload.shape.duration_seconds} 秒 · {attempt.payload.shape.clip_count} 个镜头 · {attempt.payload.shape.audio_input_count} 路声音</p>
      {attempt.payload.shape.source_bytes !== undefined ? <p>原声输入下限 {attempt.payload.shape.source_bytes.toLocaleString('zh-CN')} 字节。</p> : null}
      {cutRequested ? <p>本次包含 MP4 截取测量。</p> : null}
      <p>请求：{attempt.payload.request_id}{attempt.workId ? `；队列：${attempt.workId}` : ''}</p>
      {receipt?.wait_reason && !receipt.failure_reason ? <p>设备等待原因：{receipt.wait_reason}</p> : null}
    </details> : null}
  </section>;
}
