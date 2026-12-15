"use client";

import Link from "next/link";
import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState, type FormEvent, type KeyboardEventHandler } from "react";

import { getCreationTaskTimelineVersion } from "@/lib/api/creation-tasks";
import { CreationPlanApiError } from "@/lib/api/creation-transport";
import { getDevicePreparation, getDeviceResourceStatus } from "@/lib/api/device-preparation";
import {
  cancelCreationTaskMediaJob, checkSourceClipCutSource, getCreationTaskMediaJob, prepareSourceClipCutSource, readSourceClipCutOutput, readSourceClipCutRequest, requireSourceClipCutJob,
  requireSourceClipCutResult, resolveCreationTaskMediaResponse, retryCreationTaskMediaJob, sourceClipCutPublishedVersion, submitSourceClipCut,
  taskMediaJobLabel, taskMediaResourceCheckLabel, TaskMediaJobError, type SourceClipCutInput,
} from "@/lib/api/task-media";
import { ApiRequestError } from "@/lib/api/transport";
import { readLocalMemberToken } from "@/lib/local-member-auth";
import type { TaskMediaJob } from "@/lib/types";
import { readCpuPreparationAttempt } from "../cpu-preparation-attempt";
import { Button } from "../ui/button";
import { WorkspaceVideo } from "../workbench/WorkspaceMedia";
import { errorDetails } from "./request-errors";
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
    throw new Error("无法核对本机保存的原截取请求。");
  }
  const publication = saved.observedPublication;
  if (publication !== undefined && (!saved.jobId || typeof publication?.id !== "string" || !publication.id
      || publication.id === saved.input.base_version_id || !Number.isSafeInteger(publication.sequence)
      || publication.sequence <= saved.baseSequence)) {
    throw new Error("无法核对本机保存的截取发布记录。");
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

function failureMessage(cause: unknown) {
  if (cause instanceof ApiRequestError) {
    try {
      const detail = JSON.parse(cause.message).detail;
      if (typeof detail === "string") return detail;
    } catch { /* Retain the original service message. */ }
  }
  const details = errorDetails(cause);
  return [details.message, details.repairAction].filter(Boolean).join(" ");
}

function cutStatus(job: TaskMediaJob) {
  if (job.status === "queued") return taskMediaJobLabel(job);
  if (job.status === "running") return "正在截取并保存 MP4…";
  if (job.status === "interrupted") return "截取已中断，等待原作业恢复。";
  if (job.status === "cancelled") return "原截取作业已取消。";
  if (job.status === "stale") return "原版本、素材或准备回执已失效。";
  if (job.status === "failed") return job.failure_reason === "result_invalid" ? "原截取文件已丢失或发生变化。" : "截取未完成。";
  return "截取作业已完成，正在核对登记版本。";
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
    }).catch(cause => { if (!controller.signal.aborted) setFailure(failureMessage(cause)); });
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
  const warningId = useId();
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
    const job = await readSourceClipCutRequest(taskId, original.input, signal);
    signal.throwIfAborted();
    const saved = job ? rememberCutJob(key, original, job.job_id) : readAttempt(key);
    if (!saved || !sameCutInput(saved.input, original.input) || saved.baseSequence !== original.baseSequence) {
      throw new Error("另一窗口已更新原截取记录，请关闭后重新打开。");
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
      if (!saved || saved.jobId) return;
      setRecovering(true);
      const pending = pendingSubmissions.get(key);
      if (pending?.requestId === saved.input.request_id) {
        const failure = await pending.settled.then(() => null, cause => ({ cause }));
        signal.throwIfAborted();
        saved = readAttempt(key);
        callbacks.current.restoreAttempt(saved);
        if (!saved && failure) throw failure.cause;
      }
      if (saved && !saved.jobId) await lookupOriginal(saved, current.actor_scope, signal);
    }).catch(cause => { if (!signal.aborted) setFailure(failureMessage(cause)); })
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
        if (current.actor_scope !== scope) throw new Error("当前设备或成员已变化，请关闭后重新打开截取。");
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
            throw new Error("截取回执与作品历史版本不一致，原截取请求已保留。");
          }
          observedPublication = { id: historical.id, sequence: historical.sequence };
        } else {
          throw new Error("截取回执已返回，当前作品版本与登记结果不一致。");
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
        if (!signal.aborted && !(cause instanceof TaskMediaJobError)) setFailure(failureMessage(cause));
      }
    };
    void read();
    return () => controller.abort();
  }, [originalInput, originalSequence, jobId, taskId, baseVersionId, target.baseSequence, scope, readRevision]);

  async function run(action: (scope: string, signal: AbortSignal) => Promise<void>) {
    const signal = lifetime.current;
    if (!scope || !signal || signal.aborted || interaction.current) return;
    interaction.current = true;
    setBusy(true);
    setFailure(null);
    try {
      const current = await getDeviceResourceStatus(signal);
      signal.throwIfAborted();
      if (current.actor_scope !== scope) throw new Error("当前设备或成员已变化，请关闭后重新打开截取。");
      await action(scope, signal);
    } catch (cause) {
      if (!signal.aborted) setFailure(failureMessage(cause));
    } finally {
      interaction.current = false;
      if (!signal.aborted) setBusy(false);
    }
  }

  function checkPreparation(useRecent = false) {
    if (useRecent && receiptInput !== "") return;
    const member = useRecent ? readLocalMemberToken() : null;
    setVerifiedId(null);
    void run(async (actorScope, signal) => {
      const saved = useRecent ? readCpuPreparationAttempt(actorScope) : null;
      const id = useRecent ? saved?.workId ?? "" : receiptInput.trim();
      if (useRecent && (saved?.payload.shape.measure_mp4_cut !== true || !preparationId.test(id))) {
        throw new Error("当前身份没有可核对的最近截取准备。请在设置查看基础媒体准备，或手动输入已有编号。");
      }
      if (!preparationId.test(id)) throw new Error("请粘贴设置中复制的 32 位截取准备回执编号。");
      const receipt = await getDevicePreparation(id, actorScope, signal);
      signal.throwIfAborted();
      if (receipt.state !== "done") throw new Error("这次准备尚未完成，请在设置中核对原回执。");
      const measurement = "mp4_cut_measurement" in receipt ? receipt.mp4_cut_measurement : undefined;
      if (measurement !== "recorded") {
        throw new Error(measurement === "not_requested" ? "这次准备未选择 MP4 截取测量。" : "这份回执的截取测量状态未知，请在设置核对。");
      }
      await checkSourceClipCutSource(taskId, baseVersionId, target.assetId, signal);
      signal.throwIfAborted();
      if (useRecent) {
        const current = await getDeviceResourceStatus(signal);
        signal.throwIfAborted();
        if (current.actor_scope !== actorScope || member !== readLocalMemberToken() || latestVersionId.current !== baseVersionId) {
          throw new Error("当前成员、设备或作品版本已变化，请重新核对截取准备。");
        }
        const latest = readCpuPreparationAttempt(actorScope);
        if (latest?.workId !== id || latest.payload.request_id !== saved?.payload.request_id || !latest.payload.shape.measure_mp4_cut) {
          throw new Error("最近一次截取准备已变化，请重新核对。");
        }
        setDraft({ start, end, receipt: receipt.id });
      }
      setVerifiedId(receipt.id);
    });
  }

  async function submit(original: Attempt, actorScope: string, signal: AbortSignal, resubmit = false) {
    const key = storageKey(actorScope, taskId);
    const existing = readAttempt(key);
    if (resubmit && (!existing || !sameCutInput(existing.input, original.input)
        || existing.baseSequence !== original.baseSequence)) {
      throw new Error("本机保存的原截取请求已变化，请关闭后重新打开。");
    }
    if (existing?.jobId || existing && !sameCutInput(existing.input, original.input)) {
      restoreAttempt(existing);
      return;
    }
    if (latestVersionId.current !== original.input.base_version_id) throw new Error("作品版本已变化，无法重新提交原截取。");
    // Save before any write so a lost response or a reopened workbench can use the exact same input.
    if (!existing) localStorage.setItem(key, JSON.stringify(original));
    setAttempt(existing ?? original);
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
      // First-send admission rejections precede submission. An earlier unobserved
      // response may already have committed, so keep its original request.
      if (!existing && cause instanceof CreationPlanApiError
          && ([403, 409, 422].includes(cause.status) || cause.submissionEffect === "not_submitted")) {
        const pending = readAttempt(key);
        if (pending?.input.request_id === original.input.request_id && !pending.jobId) {
          localStorage.removeItem(key);
          if (!signal.aborted) {
            setAttempt(null);
            setVerifiedId(null);
          }
        }
      }
      throw cause;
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
  const canResubmit = originalMissing && current && baseVersionId === attempt.input.base_version_id
    && target.baseSequence === attempt.baseSequence && target.assetId === attempt.input.asset_id
    && target.clipNumber === attempt.clipNumber && attempt.input.start_seconds >= target.start
    && attempt.input.end_seconds <= target.end;

  function checkOriginal(original: Attempt, resubmit: boolean) {
    setMissingRequestId(null);
    void run(async (actorScope, signal) => {
      const saved = await lookupOriginal(original, actorScope, signal);
      if (!resubmit || saved.jobId) return;
      // A missing receipt can race a committed submission, so retain the original UUID and exact input.
      setMissingRequestId(null);
      const detail = await getCreationTaskTimelineVersion(taskId, original.input.base_version_id);
      if (detail.task_id !== taskId || detail.version.id !== original.input.base_version_id
          || detail.version.sequence !== original.baseSequence || detail.version.is_current !== true) {
        throw new Error("作品版本已变化，无法重新提交原截取。");
      }
      signal.throwIfAborted();
      const device = await getDeviceResourceStatus(signal);
      signal.throwIfAborted();
      if (device.actor_scope !== actorScope) throw new Error("当前设备或成员已变化，请关闭后重新打开截取。");
      await checkSourceClipCutSource(taskId, original.input.base_version_id, original.input.asset_id, signal);
      signal.throwIfAborted();
      await submit(original, actorScope, signal, true);
    });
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
      <p role="status">{savedVersion ? `MP4 已保存到作品，登记于第 ${savedVersion.sequence} 版。`
        : previousPublication ? `原截取已登记于第 ${previousPublication.sequence} 版，当前作品版本已变化。`
        : job ? cutStatus(job) : attempt.jobId ? "正在读取原截取作业…" : recovering ? "正在核对原截取提交…"
        : originalMissing ? "暂未读到原截取回执。" : "原请求尚未取得队列回执。"}</p>
      {job?.status === "failed" && job.failure_reason && job.failure_reason !== "result_invalid" ? <p>原因：{job.failure_reason}</p> : null}
      {job?.repair_action ? <p>{job.repair_action}</p> : null}
      {job?.resource_wait ? <details><summary>设备等待条件</summary><p>{job.resource_wait.summary}</p>
        <ul>{job.resource_wait.checks.map(check => <li key={check.metric}>{taskMediaResourceCheckLabel(check)}</li>)}</ul>
      </details> : null}
      {savedVersion && !savedCurrent ? <p>作品当前版本已变化，请从历史核对原登记版本。</p> : null}
      {savedCurrent && attempt.jobId ? <CutOutput taskId={taskId} jobId={attempt.jobId} clipNumber={attempt.clipNumber} /> : null}
      <div className={styles.actions}>
        {!attempt.jobId ? <Button type="button" variant="outline" disabled={busy || recovering}
          onClick={() => checkOriginal(attempt, false)}>核对原提交</Button> : null}
        {canResubmit ? <Button type="button" disabled={busy || recovering}
          onClick={() => checkOriginal(attempt, true)}>按原请求重新提交</Button> : null}
        {attempt.jobId && failure ? <Button variant="outline" disabled={busy} onClick={() => {
          setFailure(null); setReadRevision(value => value + 1);
        }}>重读原作业</Button> : null}
        {taskBusy ? <Button variant="outline" disabled={busy} onClick={() => void run(async (_, signal) => {
          await cancelCreationTaskMediaJob(taskId, job.job_id);
          if (!signal.aborted) setReadRevision(value => value + 1);
        })}>取消截取</Button> : null}
        {originalRetry ? <Button variant="outline" disabled={busy} onClick={() => void run(async (_, signal) => {
          await retryCreationTaskMediaJob(taskId, job.job_id);
          if (!signal.aborted) setReadRevision(value => value + 1);
        })}>重试原作业</Button> : null}
        {canStartAnother ? <Button variant="ghost" disabled={busy} onClick={() => void run(async actorScope => {
          const key = storageKey(actorScope, taskId);
          if (readAttempt(key)?.input.request_id !== attempt.input.request_id) {
            throw new Error("另一窗口已更新原截取记录，请关闭后重新打开。");
          }
          localStorage.removeItem(key);
          setAttempt(null); setJob(null); setSavedVersion(null); setVerifiedId(null);
        })}>截取另一段</Button> : null}
      </div>
    </> : !current ? <p role="status">作品版本已变化，请关闭后重新选择镜头。</p> : scope ? <form className={styles.form} onSubmit={startCut} onKeyDown={event => {
      if (event.key === "Enter" && !event.nativeEvent.isComposing && event.target instanceof HTMLInputElement) event.preventDefault();
    }}>
      <p>从镜头绑定的原素材截出一段有声 MP4，保存到当前作品。</p>
      <div className={styles.fields}>
        <label>原片起点（秒）<input type="number" required min={target.start} max={target.end} step="any" value={start}
          disabled={busy} onChange={event => setDraft({ start: event.target.value, end, receipt: receiptInput })} /></label>
        <label>原片终点（秒）<input type="number" required min={target.start} max={target.end} step="any" value={end}
          disabled={busy} onChange={event => setDraft({ start, end: event.target.value, receipt: receiptInput })} /></label>
      </div>
      {inRange ? <p>截取时长 {Number((endValue - startValue).toFixed(3))} 秒</p> : null}
      <label>截取准备回执编号<input value={receiptInput} required autoComplete="off" spellCheck={false} disabled={busy}
        aria-describedby={warningId} onChange={event => { setDraft({ start, end, receipt: event.target.value }); setVerifiedId(null); }} /></label>
      <p id={warningId}>也可从<Link href="/settings?section=runtime">设置 → 高级诊断 → 基础媒体准备</Link>复制编号后手动核对。</p>
      {sourceProbeRequested ? <p role="status">已请求原片检测。等待设备完成后，请重新核对回执。</p> : null}
      {boundReceipt ? <p role="status">已核对这份准备回执。提交时会复查素材、工具、区间和额度。</p> : null}
      <div className={styles.actions}>
        <Button type="button" variant="outline" disabled={busy || receiptInput !== ""}
          onClick={() => checkPreparation(true)}>核对最近一次截取准备</Button>
        <Button type="button" variant="outline" disabled={busy || !scope || !current} onClick={() => {
          void run(async (_, signal) => {
            const receipt = await prepareSourceClipCutSource(taskId, baseVersionId, target.assetId, signal);
            signal.throwIfAborted();
            if (!receipt.request_id) throw new Error("未收到原片检测请求回执。");
            setSourceProbeRequested(true);
          });
        }}>检测截取素材</Button>
        <Button type="button" variant="outline" disabled={busy || !scope || !current} onClick={() => checkPreparation()}>核对回执</Button>
        <Button type="submit" disabled={!scope || busy || !current || !boundReceipt || !inRange}>{busy && boundReceipt ? "正在提交…" : "截取并保存"}</Button>
      </div>
    </form> : null}
    {failure ? <p role="alert" className={styles.error}>{failure}</p> : null}
  </div>;
}
