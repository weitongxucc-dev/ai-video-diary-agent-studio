"use client";

import Link from "next/link";
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type FormEvent, type KeyboardEventHandler } from "react";

import { getCreationTaskTimelineVersion } from "@/lib/api/creation-tasks";
import { CreationPlanApiError } from "@/lib/api/creation-transport";
import { getDevicePreparation, getDeviceResourceStatus } from "@/lib/api/device-preparation";
import {
  cancelCreationTaskMediaJob, checkSourceClipCutSource, getCreationTaskMediaJob, prepareSourceClipCutSource, readSourceClipCutOutput, readSourceClipCutRequest, requireSourceClipCutJob,
  requireSourceClipCutResult, resolveCreationTaskMediaResponse, retryCreationTaskMediaJob, sourceClipCutPublishedVersion, submitSourceClipCut,
  taskMediaJobLabel, TaskMediaJobError, type SourceClipCutInput,
} from "@/lib/api/task-media";
import { ApiRequestError } from "@/lib/api/transport";
import { readLocalMemberToken } from "@/lib/local-member-auth";
import type { TaskMediaJob } from "@/lib/types";
import { formatCpuPreparationTime, readCpuCutPreparations } from "../cpu-preparation-attempt";
import { Button } from "../ui/button";
import { WorkspaceVideo } from "../workbench/WorkspaceMedia";
import styles from "./SourceClipCut.module.css";

export type SourceClipCutTarget = {
  taskId: string;
  baseVersionId: string;
  baseSequence: number;
  assetId: string;
  clipNumber: number;
  sourceName: string;
  start: number;
  end: number;
};

type CutDraft = { start: string; end: string; receipt: string };
const emptyDraft = (target: SourceClipCutTarget): CutDraft => ({
  start: String(target.start), end: String(target.end), receipt: "",
});
type SourceClipCutProps = {
  target: SourceClipCutTarget;
  currentVersionId: string | null;
  onJob: (job: TaskMediaJob) => void;
  onPublished: (versionId: string, signal: AbortSignal) => Promise<number | null>;
  draft?: { value: CutDraft | undefined; onChange: (value: CutDraft | null) => void };
};

export function SourceClipCutPanel({ id, draftKey, open, active, onClose, onKeyDown, ...cut }: Omit<SourceClipCutProps, "draft"> & {
  id: string;
  draftKey: string;
  open: boolean;
  active: boolean;
  onClose: () => void;
  onKeyDown: KeyboardEventHandler<HTMLElement>;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  const [drafts, setDrafts] = useState(() => new Map<string, CutDraft>());
  useEffect(() => setDrafts(new Map()), [cut.currentVersionId]);
  const visible = open && active;
  useLayoutEffect(() => {
    if (open) heading.current?.focus({ preventScroll: true });
  }, [open, draftKey]);

  return <section id={id} data-source-cut-panel="" className={styles.panel} hidden={!visible}
    aria-labelledby={`${id}-heading`} onKeyDown={onKeyDown}>
    <header className={styles.panelHeader}>
      <h3 id={`${id}-heading`} ref={heading} tabIndex={-1}>截取并保存</h3>
      <Button type="button" variant="ghost" onClick={onClose}>收起截取</Button>
    </header>
    <div className={styles.panelBody}>
      {visible ? <SourceClipCut key={draftKey} {...cut} draft={{ value: drafts.get(draftKey), onChange: value => {
        setDrafts(saved => {
          if (value === null && !saved.has(draftKey)) return saved;
          const next = new Map(saved);
          if (value === null) next.delete(draftKey);
          else next.set(draftKey, value);
          return next;
        });
      } }} /> : null}
    </div>
  </section>;
}

type PublishedCut = { id: string; sequence: number };
type Attempt = {
  input: SourceClipCutInput;
  sourceName: string;
  clipNumber: number;
  baseSequence: number;
  jobId?: string;
  observedPublication?: PublishedCut;
};
const preparationId = /^[0-9a-f]{32}$/;
const requestId = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const validRange = (start: number, end: number) => Number.isFinite(start) && Number.isFinite(end) && start >= 0 && end > start;
const storageKey = (scope: string, taskId: string) => `yaohe:source-clip-cut:v1:${scope}:${taskId}`;
// A panel can reopen while its original POST is still settling in this page.
const pendingSubmissions = new Map<string, { requestId: string; settled: Promise<void> }>();

function readAttempt(key: string): Attempt | null {
  const value = localStorage.getItem(key);
  if (!value) return null;
  const saved = JSON.parse(value) as Attempt;
  if (!saved?.input || !requestId.test(saved.input.request_id) || !preparationId.test(saved.input.preparation_request_id)
      || !saved.input.base_version_id || !saved.input.asset_id || !validRange(saved.input.start_seconds, saved.input.end_seconds)
      || typeof saved.sourceName !== "string" || !Number.isSafeInteger(saved.clipNumber) || !Number.isSafeInteger(saved.baseSequence)
      || (saved.jobId !== undefined && (typeof saved.jobId !== "string" || !saved.jobId))) {
    throw new CutFeedback("无法核对本机保存的原截取记录。");
  }
  const publication = saved.observedPublication;
  if (publication !== undefined && (!saved.jobId || typeof publication?.id !== "string" || !publication.id
      || publication.id === saved.input.base_version_id || !Number.isSafeInteger(publication.sequence)
      || publication.sequence <= saved.baseSequence)) {
    throw new CutFeedback("无法核对本机保存的截取保存记录。");
  }
  return saved;
}

function sameCutInput(saved: SourceClipCutInput, original: SourceClipCutInput): boolean {
  return saved.request_id === original.request_id && saved.base_version_id === original.base_version_id
    && saved.asset_id === original.asset_id && saved.start_seconds === original.start_seconds
    && saved.end_seconds === original.end_seconds && saved.preparation_request_id === original.preparation_request_id;
}

function rememberCutJob(key: string, original: Attempt, jobId: string): Attempt | null {
  const saved = readAttempt(key);
  if (!saved || !sameCutInput(saved.input, original.input) || saved.baseSequence !== original.baseSequence
      || (saved.jobId && saved.jobId !== jobId)) return null;
  const received = { ...saved, jobId };
  localStorage.setItem(key, JSON.stringify(received));
  return received;
}

class CutFeedback extends Error {}

function failureMessage(cause: unknown, fallback: string) {
  return cause instanceof CutFeedback ? cause.message : fallback;
}

function availableCutPreparations(scope: string) {
  try {
    return readCpuCutPreparations(scope);
  } catch {
    throw new CutFeedback("暂时无法读取本机的截取准备，请在设置查看。");
  }
}

function cutStatus(job: TaskMediaJob) {
  if (job.status === "queued") return taskMediaJobLabel(job);
  if (job.status === "running") return "正在截取并保存 MP4…";
  if (job.status === "interrupted") return "截取已中断，等待恢复。";
  if (job.status === "cancelled") return "已取消这次截取。";
  if (job.status === "stale") return "原版本、素材或设备准备已失效。请重新核对。";
  if (job.status === "failed") return job.failure_reason === "result_invalid" ? "原截取文件已丢失或发生变化。" : "截取未完成。请先核对原片是否还能打开。";
  return "已完成截取，正在确认保存到了哪一版。";
}

export function CutOutput({ taskId, jobId, clipNumber }: { taskId: string; jobId: string; clipNumber?: number }) {
  const [opened, setOpened] = useState(false);
  const [url, setUrl] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  useEffect(() => {
    if (!opened) return;
    const controller = new AbortController();
    let output: string | undefined;
    void readSourceClipCutOutput(taskId, jobId, controller.signal).then(blob => {
      if (controller.signal.aborted) return;
      output = URL.createObjectURL(blob);
      setUrl(output);
    }).catch(cause => { if (!controller.signal.aborted) setFailure(failureMessage(cause, "暂时无法打开截取文件，请收起后重新打开。")); });
    return () => { controller.abort(); if (output) URL.revokeObjectURL(output); };
  }, [opened, taskId, jobId]);
  return <div className={styles.form}>
    <Button variant="outline" type="button" aria-expanded={opened} onClick={() => {
      setUrl(null); setFailure(null); setOpened(value => !value);
    }}>{opened ? "收起截取文件" : "打开截取文件"}</Button>
    {opened && failure ? <p role="alert">{failure}</p> : opened && !url ? <p role="status">正在读取原 MP4…</p> : null}
    {opened && url ? <>
      <WorkspaceVideo aria-label="已保存的截取片段" controls playsInline preload="none" src={url}
        width={640} height={360} className={styles.video} onError={() => setFailure("截取文件无法播放。")} />
      <a href={url} download={clipNumber === undefined ? "原片截取.mp4" : `镜头-${clipNumber}-截取.mp4`}>下载 MP4</a>
    </> : null}
  </div>;
}

export function SourceClipCut({ target, currentVersionId, onJob, onPublished, draft }: SourceClipCutProps) {
  const { taskId, baseVersionId } = target;
  const [scope, setScope] = useState<string | null>(null);
  const [attempt, setAttempt] = useState<Attempt | null>(null);
  const [job, setJob] = useState<TaskMediaJob | null>(null);
  const [savedVersion, setSavedVersion] = useState<PublishedCut | null>(null);
  const [readRevision, setReadRevision] = useState(0);
  const [scopeRevision, setScopeRevision] = useState(0);
  const [busy, setBusy] = useState(false);
  const [recovering, setRecovering] = useState(false);
  const [missingRequestId, setMissingRequestId] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [localDraft, setLocalDraft] = useState<CutDraft | null>(null);
  const { start, end, receipt: receiptInput } = (draft ? draft.value : localDraft) ?? emptyDraft(target);
  const setDraft = draft?.onChange ?? setLocalDraft;
  const [verifiedId, setVerifiedId] = useState<string | null>(null);
  const [preparations, setPreparations] = useState<ReturnType<typeof readCpuCutPreparations>>([]);
  const interaction = useRef(false);
  const lifetime = useRef<AbortSignal | null>(null);
  const latestVersionId = useRef(currentVersionId);
  latestVersionId.current = currentVersionId;
  const [sourceProbeRequested, setSourceProbeRequested] = useState(false);
  const callbacks = useRef({ onJob, onPublished, restoreAttempt });
  callbacks.current = { onJob, onPublished, restoreAttempt };

  function clearAcceptedDraft(saved: Attempt) {
    if (saved.input.base_version_id === baseVersionId && saved.baseSequence === target.baseSequence
        && saved.input.asset_id === target.assetId && saved.clipNumber === target.clipNumber && saved.sourceName === target.sourceName) {
      setDraft(null);
    }
  }

  function restoreAttempt(saved: Attempt | null) {
    setAttempt(saved);
    if (saved?.jobId) clearAcceptedDraft(saved);
  }

  const lookupOriginal = useCallback(async (original: Attempt, actorScope: string, signal: AbortSignal) => {
    const key = storageKey(actorScope, taskId);
    const job = await readSourceClipCutRequest(taskId, original.input, signal).catch(() => {
      throw new CutFeedback("暂时无法核对这次截取，请稍后再核对。");
    });
    signal.throwIfAborted();
    const saved = job ? rememberCutJob(key, original, job.job_id) : readAttempt(key);
    if (!saved || !sameCutInput(saved.input, original.input) || saved.baseSequence !== original.baseSequence) {
      throw new CutFeedback("另一窗口已更新原截取记录，请关闭后重新打开。");
    }
    callbacks.current.restoreAttempt(saved);
    if (!saved.jobId) setMissingRequestId(original.input.request_id);
    return saved;
  }, [taskId]);

  useEffect(() => {
    const controller = new AbortController();
    lifetime.current = controller.signal;
    const signal = controller.signal;
    setMissingRequestId(null);
    void getDeviceResourceStatus(signal).then(async current => {
      if (signal.aborted) return;
      const key = storageKey(current.actor_scope, taskId);
      let saved = readAttempt(key);
      callbacks.current.restoreAttempt(saved);
      setScope(current.actor_scope);
      if (!saved) {
        setPreparations(availableCutPreparations(current.actor_scope));
        return;
      }
      if (saved.jobId) return;
      setRecovering(true);
      const pending = pendingSubmissions.get(key);
      if (pending?.requestId === saved.input.request_id) {
        const failure = await pending.settled.then(() => null, cause => ({ cause }));
        signal.throwIfAborted();
        saved = readAttempt(key);
        callbacks.current.restoreAttempt(saved);
        if (!saved) {
          setPreparations(availableCutPreparations(current.actor_scope));
          if (failure) throw failure.cause;
        }
      }
      if (saved && !saved.jobId) await lookupOriginal(saved, current.actor_scope, signal);
    }).catch(cause => { if (!signal.aborted) setFailure(failureMessage(cause, "暂时无法读取截取记录，请稍后重新打开。")); })
      .finally(() => { if (!signal.aborted) setRecovering(false); });
    return () => controller.abort();
  }, [taskId, lookupOriginal, scopeRevision]);

  const jobId = attempt?.jobId;
  const originalInput = attempt?.input;
  const originalSequence = attempt?.baseSequence;
  useEffect(() => {
    if (!jobId || !scope || !originalInput || originalSequence === undefined) return;
    const controller = new AbortController();
    const signal = controller.signal;
    setSavedVersion(null);
    const read = async () => {
      try {
        const response = await getCreationTaskMediaJob(taskId, jobId, signal);
        const publication = await resolveCreationTaskMediaResponse(taskId, response, "media_output", {
          signal, baseVersionId: originalInput.base_version_id,
          onUpdate: value => {
            requireSourceClipCutJob(taskId, value, originalInput.base_version_id, jobId);
            setJob(value);
            callbacks.current.onJob(value);
          },
        }).then(result => ({
          versionId: requireSourceClipCutResult(taskId, jobId, originalInput, result).timeline_version_id,
          hasCurrentResult: true,
        }), cause => {
          if (!(cause instanceof TaskMediaJobError) || cause.job.status !== "stale") throw cause;
          return { versionId: sourceClipCutPublishedVersion(cause.job, originalInput), hasCurrentResult: false };
        });
        const { versionId, hasCurrentResult } = publication;
        if (!versionId) return;
        const current = await getDeviceResourceStatus(signal);
        if (signal.aborted) return;
        if (current.actor_scope !== scope) throw new CutFeedback("当前设备或成员已变化，请关闭后重新打开截取。");
        const sequence = hasCurrentResult ? await callbacks.current.onPublished(versionId, signal) : null;
        if (signal.aborted) return;
        let observedPublication: PublishedCut;
        if (sequence !== null && Number.isSafeInteger(sequence) && sequence > originalSequence) {
          observedPublication = { id: versionId, sequence };
          setSavedVersion(observedPublication);
        } else if (sequence === null && latestVersionId.current === baseVersionId && target.baseSequence > originalSequence) {
          const detail = await getCreationTaskTimelineVersion(taskId, versionId);
          if (signal.aborted) return;
          const historical = detail.version;
          if (detail.task_id !== taskId || historical.id !== versionId
              || historical.parent_version_id !== originalInput.base_version_id || historical.is_current !== false
              || historical.id === latestVersionId.current || latestVersionId.current !== baseVersionId
              || !Number.isSafeInteger(historical.sequence) || historical.sequence <= originalSequence
              || historical.sequence >= target.baseSequence) {
            throw new CutFeedback("截取结果与作品历史版本不一致，原截取记录已保留。");
          }
          observedPublication = { id: historical.id, sequence: historical.sequence };
        } else {
          throw new CutFeedback("当前作品版本与截取结果不一致，请查看作品历史。");
        }
        // Retain the observed terminal result for dismissing an old receipt.
        // Opening bytes still requires today's authorized result and version.
        const key = storageKey(scope, taskId);
        const persisted = readAttempt(key);
        if (persisted?.jobId === jobId && persisted.input.request_id === originalInput.request_id) {
          localStorage.setItem(key, JSON.stringify({ ...persisted, observedPublication }));
          setAttempt(current => current?.jobId === jobId ? { ...current, observedPublication } : current);
        }
      } catch (cause) {
        if (!signal.aborted && !(cause instanceof TaskMediaJobError)) setFailure(failureMessage(cause, "暂时无法核对这次截取的状态，请稍后重新读取。"));
      }
    };
    void read();
    return () => controller.abort();
  }, [originalInput, originalSequence, jobId, taskId, baseVersionId, target.baseSequence, scope, readRevision]);

  async function run(action: (scope: string, signal: AbortSignal) => Promise<void>, fallback = "暂时无法完成这次截取操作，请稍后再试。") {
    const signal = lifetime.current;
    if (!scope || !signal || signal.aborted || interaction.current) return;
    interaction.current = true;
    setBusy(true);
    setFailure(null);
    try {
      const current = await getDeviceResourceStatus(signal);
      signal.throwIfAborted();
      if (current.actor_scope !== scope) throw new CutFeedback("当前设备或成员已变化，请关闭后重新打开截取。");
      await action(scope, signal);
    } catch (cause) {
      if (!signal.aborted) setFailure(failureMessage(cause, fallback));
    } finally {
      interaction.current = false;
      if (!signal.aborted) setBusy(false);
    }
  }

  function checkPreparation() {
    const member = readLocalMemberToken();
    setVerifiedId(null);
    void run(async (actorScope, signal) => {
      const available = availableCutPreparations(actorScope);
      setPreparations(available);
      const selected = available.find(item => item.workId === receiptInput) ?? (!receiptInput ? available[0] : undefined);
      if (!selected) throw new CutFeedback(available.length
        ? "原来的准备暂时不可用，请选择另一项准备后重新核对。"
        : "还没有可核对的截取准备。请在设置完成基础媒体准备，再回到这里核对。");
      const { workId } = selected;
      const receipt = await getDevicePreparation(workId, actorScope, signal).catch(cause => {
        if (cause instanceof ApiRequestError && cause.status === 403) throw new CutFeedback("当前成员无法查看这次截取准备，请选择可使用的准备。");
        if (cause instanceof ApiRequestError && cause.status === 404) throw new CutFeedback("找不到这次截取准备，请选择其他准备或在设置中准备。");
        throw new CutFeedback("暂时无法核对这次截取准备，请稍后再试。");
      });
      signal.throwIfAborted();
      if (receipt.state !== "done") throw new CutFeedback("这次准备尚未完成，请在设置查看进度。");
      if (receipt.mp4_cut_measurement !== "recorded") throw new CutFeedback(receipt.mp4_cut_measurement === "not_requested"
        ? "这次准备未包含截取测量，请选择其他准备。"
        : "暂时无法确认这次准备包含截取测量，请在设置核对。");
      await checkSourceClipCutSource(taskId, baseVersionId, target.assetId, signal).catch(() => {
        throw new CutFeedback("暂时无法确认这段原片可以截取，请检测截取素材后重新核对。");
      });
      signal.throwIfAborted();
      const current = await getDeviceResourceStatus(signal);
      signal.throwIfAborted();
      if (current.actor_scope !== actorScope || member !== readLocalMemberToken() || latestVersionId.current !== baseVersionId) {
        throw new CutFeedback("当前成员、设备或作品版本已变化，请重新核对截取准备。");
      }
      const latest = availableCutPreparations(actorScope);
      if (receiptInput ? !latest.some(item => item.workId === workId) : latest[0]?.workId !== workId) {
        setPreparations(latest);
        throw new CutFeedback("可用的截取准备已变化，请重新选择后核对。");
      }
      setDraft({ start, end, receipt: receipt.id });
      setVerifiedId(receipt.id);
    });
  }

  async function submit(original: Attempt, actorScope: string, signal: AbortSignal) {
    const key = storageKey(actorScope, taskId);
    const existing = readAttempt(key);
    if (existing) {
      restoreAttempt(existing);
      return;
    }
    if (latestVersionId.current !== original.input.base_version_id) throw new CutFeedback("作品已有新版本，请重新选择镜头，再确定截取范围。");
    // Save before sending so an unknown response remains bound to the original input.
    localStorage.setItem(key, JSON.stringify(original));
    setAttempt(original);
    const settled = submitSourceClipCut(taskId, original.input).then(value => {
      // The request can finish after the editor has closed.
      const received = rememberCutJob(key, original, value.job_id);
      if (!received) return;
      clearAcceptedDraft(received);
      if (!signal.aborted) {
        setJob(value);
        setAttempt(received);
        callbacks.current.onJob(value);
      }
    }, cause => {
      if (cause instanceof CreationPlanApiError && (cause.submissionEffect === "not_submitted"
          || cause.submissionEffect === null && [403, 409, 422].includes(cause.status))) {
        const pending = readAttempt(key);
        if (pending?.input.request_id === original.input.request_id && !pending.jobId) {
          localStorage.removeItem(key);
          if (!signal.aborted) {
            setAttempt(null);
            setVerifiedId(null);
          }
          throw new CutFeedback("这次截取没有开始，所选范围已保留。请重新核对素材和截取准备。");
        }
      }
    });
    const pending = { requestId: original.input.request_id, settled };
    pendingSubmissions.set(key, pending);
    try {
      await settled;
    } finally {
      if (pendingSubmissions.get(key) === pending) pendingSubmissions.delete(key);
    }
  }

  const boundReceipt = verifiedId !== null && verifiedId === receiptInput.trim();
  const startValue = Number(start);
  const endValue = Number(end);
  const inRange = !!start && !!end && validRange(startValue, endValue) && startValue >= target.start && endValue <= target.end;
  const current = currentVersionId === baseVersionId;
  function startCut(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!inRange || !current || !boundReceipt || attempt || !verifiedId) return;
    const original: Attempt = { sourceName: target.sourceName, clipNumber: target.clipNumber, baseSequence: target.baseSequence,
      input: { request_id: crypto.randomUUID(), base_version_id: baseVersionId, asset_id: target.assetId,
        start_seconds: startValue, end_seconds: endValue, preparation_request_id: verifiedId } };
    void run((actorScope, signal) => submit(original, actorScope, signal));
  }

  const originalMissing = attempt !== null && !attempt.jobId && missingRequestId === attempt.input.request_id;
  function checkOriginal(original: Attempt) {
    setMissingRequestId(null);
    void run(async (actorScope, signal) => { await lookupOriginal(original, actorScope, signal); });
  }

  const taskBusy = job && ["queued", "running", "interrupted"].includes(job.status);
  const originalRetry = job && ["failed", "cancelled"].includes(job.status) && job.failure_reason !== "result_invalid"
    && currentVersionId === job.base_version_id;
  const savedCurrent = savedVersion?.id === currentVersionId;
  const observedPublication = attempt?.observedPublication;
  const previousPublication = current && observedPublication && target.baseSequence > observedPublication.sequence
    ? observedPublication : undefined;
  const canStartAnother = current && (savedVersion || previousPublication
    || job?.status === "failed" || job?.status === "cancelled");
  const selected = attempt ?? target;
  return <div className={styles.form}>
    <p>镜头 {selected.clipNumber} · {selected.sourceName} · 作品第 {selected.baseSequence} 版</p>
    {!scope && !failure ? <p role="status">正在核对设备和成员…</p> : null}
    {!scope && failure ? <Button type="button" variant="outline" onClick={() => {
      setFailure(null); setScopeRevision(value => value + 1);
    }}>重新读取截取记录</Button> : null}
    {attempt ? <>
      <p>原片 {attempt.input.start_seconds}–{attempt.input.end_seconds} 秒</p>
      <p role="status">{savedVersion ? `MP4 已保存到作品第 ${savedVersion.sequence} 版。`
        : previousPublication ? `截取文件已保存到第 ${previousPublication.sequence} 版，当前作品版本已变化。`
        : job ? cutStatus(job) : attempt.jobId ? "正在读取这次截取的状态…" : recovering ? "正在核对截取状态…"
        : originalMissing ? "暂未查到这次截取，请稍后再核对。" : "还不能确认这次截取是否已经开始。"}</p>
      {savedVersion && !savedCurrent ? <p>作品当前版本已变化，请在作品历史中查看截取文件。</p> : null}
      {savedCurrent && attempt.jobId ? <CutOutput taskId={taskId} jobId={attempt.jobId} clipNumber={attempt.clipNumber} /> : null}
      <div className={styles.actions}>
        {!attempt.jobId ? <Button type="button" variant="outline" disabled={busy || recovering}
          onClick={() => checkOriginal(attempt)}>核对截取状态</Button> : null}
        {attempt.jobId && failure ? <Button variant="outline" disabled={busy} onClick={() => {
          setFailure(null); setReadRevision(value => value + 1);
        }}>重新查看截取状态</Button> : null}
        {taskBusy ? <Button variant="outline" disabled={busy} onClick={() => void run(async (_, signal) => {
          await cancelCreationTaskMediaJob(taskId, job.job_id);
          if (!signal.aborted) setReadRevision(value => value + 1);
        }, "暂时无法确认是否已取消，请重新查看截取状态。")}>取消截取</Button> : null}
        {originalRetry ? <Button variant="outline" disabled={busy} onClick={() => void run(async (_, signal) => {
          await retryCreationTaskMediaJob(taskId, job.job_id);
          if (!signal.aborted) setReadRevision(value => value + 1);
        }, "暂时无法确认截取是否已继续，请重新查看截取状态。")}>重试这次截取</Button> : null}
        {canStartAnother ? <Button variant="ghost" disabled={busy} onClick={() => void run(async actorScope => {
          const key = storageKey(actorScope, taskId);
          if (readAttempt(key)?.input.request_id !== attempt.input.request_id) {
            throw new CutFeedback("另一窗口已更新原截取记录，请关闭后重新打开。");
          }
          setPreparations(availableCutPreparations(actorScope));
          localStorage.removeItem(key);
          setAttempt(null); setJob(null); setSavedVersion(null); setVerifiedId(null);
        })}>截取另一段</Button> : null}
      </div>
    </> : !current ? <p role="status">作品版本已变化，请关闭后重新选择镜头。</p> : scope ? <form className={styles.form} onSubmit={startCut} onKeyDown={event => {
      if (event.key === "Enter" && !event.nativeEvent.isComposing && event.target instanceof HTMLInputElement) event.preventDefault();
    }}>
      <p>从镜头 {target.clipNumber} 的原片「{target.sourceName}」截出有声 MP4，保存到当前作品。</p>
      <div className={styles.fields}>
        <label>原片起点（秒）<input type="number" required min={target.start} max={target.end} step="any" value={start}
          disabled={busy} onChange={event => setDraft({ start: event.target.value, end, receipt: receiptInput })} /></label>
        <label>原片终点（秒）<input type="number" required min={target.start} max={target.end} step="any" value={end}
          disabled={busy} onChange={event => setDraft({ start, end: event.target.value, receipt: receiptInput })} /></label>
      </div>
      {inRange ? <p>当前截取 {startValue}–{endValue} 秒 · 截取时长 {Number((endValue - startValue).toFixed(3))} 秒</p> : null}
      {preparations.length ? <><label>截取准备<select value={receiptInput || preparations[0].workId}
        disabled={busy} onChange={event => { setDraft({ start, end, receipt: event.target.value }); setVerifiedId(null); }}>
        {receiptInput && !preparations.some(item => item.workId === receiptInput)
          ? <option value={receiptInput} disabled>原准备暂不可用</option> : null}
        {preparations.map(({ workId, width_px, height_px, frame_rate, duration_seconds, submittedAt }, index) => (
          <option key={workId} value={workId}>{index === 0 ? "最近记录" : `此前的准备 ${index}`} · {formatCpuPreparationTime(submittedAt)} · 准备设置 {width_px}×{height_px}、{frame_rate} 帧/秒、{duration_seconds} 秒</option>
        ))}
      </select></label>
      <p>这些准备请求来自设置，截取能力使用合成样片测量。保存时会按当前原片复核适用范围。</p></> : null}
      {!boundReceipt ? <Link href="/settings?section=runtime">查看基础媒体准备</Link> : null}
      {sourceProbeRequested ? <p role="status">已开始检测原片，完成后请重新核对。</p> : null}
      {boundReceipt ? <p role="status">已核对这次准备。保存时会复查素材、截取区间和设备条件。</p> : null}
      <div className={styles.actions}>
        <Button type="button" variant="outline" disabled={busy} onClick={checkPreparation}>核对截取准备</Button>
        <Button type="button" variant="outline" disabled={busy || !scope || !current} onClick={() => {
          void run(async (_, signal) => {
            const receipt = await prepareSourceClipCutSource(taskId, baseVersionId, target.assetId, signal);
            signal.throwIfAborted();
            if (!receipt.request_id) throw new CutFeedback("暂时无法确认检测是否开始，请在素材库查看原片状态。");
            setSourceProbeRequested(true);
          }, "暂时无法确认检测是否开始，请在素材库查看原片状态。");
        }}>检测截取素材</Button>
        <Button type="submit" disabled={!scope || busy || !current || !boundReceipt || !inRange}>{busy && boundReceipt ? "正在提交…" : "截取并保存"}</Button>
      </div>
    </form> : null}
    {failure ? <p role="alert" className={styles.error}>{failure}</p> : null}
  </div>;
}
