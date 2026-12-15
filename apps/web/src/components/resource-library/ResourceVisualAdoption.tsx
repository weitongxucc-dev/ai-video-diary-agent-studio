"use client";

import { useEffect, useRef, useState } from "react";
import { getCreationTaskWorkspace, previewCreationTaskExactEdit, confirmCreationTaskEdit, undoCreationTaskTimeline } from "@/lib/api/creation-tasks";
import { resolveCreationTaskMediaResponse } from "@/lib/api/task-media";
import { CreationPlanApiError, creationPlanRequest } from "@/lib/api/creation-transport";
import { subscribeLocalMemberTokenChanges } from "@/lib/local-member-auth";
import { readPreflightDraftScope, sameDraftScope, type DraftScope } from "@/lib/preflight-draft";
import { readVideoTemplateVersion, VideoTemplateRequestError } from "@/lib/video-template-api";
import type { CreationTaskWorkspace, CreationTaskEditPreviewResponse, CreationTaskEditOperation, CreationTaskEditResult, CreationTaskMontage, VideoTemplate } from "@/lib/types";
import type { CatalogResource } from "../EditorResourceLibraryPanel";
import { VisualTemplatePreview } from "../VisualTemplatePreview";
import styles from "../EditorResourceLibraryPanel.module.css";

class FixedTemplateMismatch extends Error {}

async function readFixedTemplate(id: unknown, version: unknown) {
  if (typeof id !== "string" || !id || typeof version !== "number" || !Number.isSafeInteger(version) || version < 1) {
    throw new VideoTemplateRequestError(404, "无法识别所选动画版本。");
  }
  const template = await readVideoTemplateVersion(id, version);
  if (template.id !== id || template.version !== version || !template.settings?.visual) {
    throw new FixedTemplateMismatch();
  }
  return template;
}

export function ResourceVisualPreview({ resource }: { resource: CatalogResource }) {
  const [template, setTemplate] = useState<VideoTemplate | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let active = true;
    setTemplate(null);
    setError(null);
    void readFixedTemplate(resource.runtime_requirements?.template_id, resource.runtime_requirements?.template_version).then(value => { if (active) setTemplate(value); })
      .catch(cause => { if (active) setError(adoptionReadIssue(cause).message); });
    return () => { active = false; };
  }, [resource]);
  return template?.settings.visual ? <VisualTemplatePreview definition={template.settings.visual} />
    : <p role={error ? "alert" : "status"}>{error ?? "正在读取动画…"}</p>;
}

function adoptionReadIssue(cause: unknown) {
  if (cause instanceof FixedTemplateMismatch) return { message: "无法读取此资源的固定动画版本，请重新选择。", retry: false };
  if (cause instanceof TypeError || (cause instanceof CreationPlanApiError && cause.status === 0)) {
    return {
      message: navigator.onLine === false
        ? "网络未连接。请恢复网络后重读作品和固定资源版本。"
        : "暂时无法连接服务。请检查连接后重读作品和固定资源版本。",
      retry: true,
    };
  }
  if (cause instanceof VideoTemplateRequestError || cause instanceof CreationPlanApiError) {
    if (cause.status === 403) return { message: "当前成员没有读取权限。请核对作品或资源的访问权限。", retry: false };
    if (cause instanceof VideoTemplateRequestError && [404, 409, 410].includes(cause.status)) {
      return { message: "此资源的固定模板版本已不可用。请重新打开资源目录核对版本。", retry: false };
    }
  }
  return { message: "暂时无法读取作品或所选动画版本，请重新读取。", retry: true };
}

type VisualAdoption = {
  proposalId: string;
  baseVersionId: string;
  overlayId: string;
  templateId: string;
  templateVersion: number;
};

type VisualAdoptionReceipt = {
  proposal_id: string;
  base_version_id: string;
  status: "proposed" | "confirmed" | "rejected" | "expired";
  result: CreationTaskEditResult | null;
};

function adoptionKey(scope: DraftScope, taskId: string) {
  return `visual-adoption:${JSON.stringify([scope.workspaceId, scope.memberId, taskId])}`;
}

function readAdoption(key: string): VisualAdoption | null {
  const stored = localStorage.getItem(key);
  if (stored === null) return null;
  const pending: VisualAdoption | null = JSON.parse(stored);
  if (!pending || ![pending.proposalId, pending.baseVersionId, pending.overlayId, pending.templateId].every(
    field => typeof field === "string" && field.length > 0,
  ) || !Number.isSafeInteger(pending.templateVersion) || pending.templateVersion < 1) {
    throw new Error();
  }
  return pending;
}

function hasAdoptedLayer(montage: CreationTaskMontage | null | undefined, pending: VisualAdoption) {
  return montage?.graphic_overlays?.some(layer => layer.kind === "template" && layer.id === pending.overlayId
    && layer.template_id === pending.templateId && layer.template_version === pending.templateVersion) ?? false;
}

function editRejection(cause: unknown) {
  if (!(cause instanceof CreationPlanApiError)) return null;
  if (cause.status === 403) return "当前成员没有修改此作品的权限。请选另一部作品，或请作品所有者添加。";
  if (cause.status === 401) return "暂时无法确认登录身份。请重新登录后核对作品。";
  if (cause.status === 404) return "当前作品或这份修改已无法打开。请返回作品核对。";
  if (cause.status === 422) return "这次添加未通过检查，请核对动画和开始位置。";
  if (cause.submissionEffect === "not_submitted" || cause.submissionEffect === "rejected") {
    return "这次添加未获接受。请重新读取作品并核对位置。";
  }
  return null;
}

/** Packaged visual resources use ordinary versioned template layers and edits. */
export function ResourceVisualAdoption({ taskId, resource, templatePin, playheadMs, onTaskUpdated, onBusyChange }: {
  taskId: string; playheadMs: number; onTaskUpdated?: () => void; onBusyChange?: (busy: boolean) => void;
} & ({resource: CatalogResource; templatePin?: never} | {resource?: never; templatePin: {id: string; version: number}})) {
  const isSticker = resource?.resource_type === "svg_sticker";
  const defaults = resource?.runtime_requirements ?? {};
  const templateId = templatePin?.id ?? defaults.template_id;
  const templateVersion = templatePin?.version ?? defaults.template_version;
  const isFullFrameTransition = defaults.adapter === "original-css-overlay";
  const [workspace, setWorkspace] = useState<CreationTaskWorkspace | null>(null);
  const [template, setTemplate] = useState<VideoTemplate | null>(null);
  const [start, setStart] = useState(Math.max(0, playheadMs / 1000));
  const [stickerDuration, setStickerDuration] = useState(resource?.preview.duration_seconds ?? 3);
  const [width, setWidth] = useState(typeof defaults.width === "number" ? defaults.width : isFullFrameTransition ? 1 : .8);
  const [x, setX] = useState(typeof defaults.x === "number" ? defaults.x : .5);
  const [y, setY] = useState(typeof defaults.y === "number" ? defaults.y : .5);
  const [scope, setScope] = useState<DraftScope | null>(null);
  const [preview, setPreview] = useState<{ response: CreationTaskEditPreviewResponse; adoption: VisualAdoption } | null>(null);
  const [pending, setPending] = useState<VisualAdoption | null>(null);
  const [storageFailed, setStorageFailed] = useState(false);
  const [applied, setApplied] = useState<CreationTaskEditOperation | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState("");
  const [readAttempt, setReadAttempt] = useState(0);
  const [readIssue, setReadIssue] = useState<ReturnType<typeof adoptionReadIssue> | null>(null);
  const lifetime = useRef<AbortController | null>(null);
  useEffect(() => {
    onBusyChange?.(busy);
    return () => onBusyChange?.(false);
  }, [busy, onBusyChange]);
  useEffect(() => {
    const controller = new AbortController();
    lifetime.current = controller;
    setWorkspace(null);
    setTemplate(null);
    setScope(null);
    setPreview(null);
    setPending(null);
    setApplied(null);
    setBusy(false);
    setError(null);
    setNotice("");
    setStorageFailed(false);
    setReadIssue(null);

    void Promise.all([getCreationTaskWorkspace(taskId), readPreflightDraftScope()]).then(([work, currentScope]) => {
      if (controller.signal.aborted) return;
      if (work.task.id !== taskId || work.task.workspace_id !== currentScope.workspaceId) throw new Error();
      try {
        setPending(readAdoption(adoptionKey(currentScope, taskId)));
      } catch {
        setStorageFailed(true);
      }
      setWorkspace(work);
      setScope(currentScope);
    }).catch(cause => {
      if (!controller.signal.aborted) setReadIssue(adoptionReadIssue(cause));
    });

    void readFixedTemplate(templateId, templateVersion).then(value => {
      if (!controller.signal.aborted) setTemplate(value);
    }).catch(cause => {
      if (!controller.signal.aborted) setReadIssue(adoptionReadIssue(cause));
    });

    const unsubscribe = subscribeLocalMemberTokenChanges(() => {
      controller.abort();
      setReadAttempt(value => value + 1);
    });
    return () => { controller.abort(); unsubscribe(); };
  }, [taskId, templateId, templateVersion, readAttempt]);
  const name = resource?.name ?? template?.name;
  const definition = template?.settings.visual;
  const duration = workspace?.montage?.duration_seconds ?? 0;
  const span = isSticker ? stickerDuration : definition?.duration_seconds ?? 0;
  const valid = !!definition && Number.isFinite(start) && start >= 0 && span >= .04 && start + span <= duration
    && width >= .05 && width <= 1 && x >= 0 && x <= 1 && y >= 0 && y <= 1;

  async function prepare() {
    if (!workspace || !scope || !template || !definition || !valid || busy || pending || storageFailed) return;
    const signal = lifetime.current!.signal;
    setBusy(true); setError(null); setPreview(null); setNotice("");
    try {
      const [latest, currentScope] = await Promise.all([getCreationTaskWorkspace(taskId), readPreflightDraftScope()]);
      if (signal.aborted) return;
      if (!sameDraftScope(currentScope, scope) || latest.task.id !== taskId || latest.task.workspace_id !== scope.workspaceId) {
        setError("当前成员或作品已变化。请重新打开作品再添加。");
        return;
      }
      if (latest.task.current_timeline_version_id !== workspace.task.current_timeline_version_id) {
        setWorkspace(latest);
        setError("作品已更新，请核对位置后重新准备。");
        return;
      }
      let overlayDefinition = {
        ...definition,
        values: {
          ...Object.fromEntries(definition.bindings.map(binding => [binding.key, binding.default])),
          ...definition.values,
        },
      };
      if (isFullFrameTransition) {
        const [w, h] = (workspace.montage?.aspect_ratio ?? workspace.plan.aspect_ratio).split(":").map(Number);
        overlayDefinition = { ...overlayDefinition, width: 384, height: Math.round(384 * h / w) };
      }
      const baseVersionId = latest.task.current_timeline_version_id;
      if (!baseVersionId) {
        setError("当前作品还没有时间线，请先准备视频剪辑。");
        return;
      }
      const overlayId = crypto.randomUUID();
      const input = {
        operation_type: "EditGraphicOverlay" as const, overlay_action: "add" as const,
        expected_timeline_version_id: baseVersionId, expected_timeline_sequence: latest.task.timeline_sequence,
        graphic_overlay: {
          kind: "template" as const, id: overlayId, name: templatePin ? template.name : `${name} · v${resource?.version}`,
          template_id: template.id, template_version: template.version,
          definition: overlayDefinition,
          start_seconds: start, end_seconds: start + span, x, y, width,
          opacity: 1, keyframes: [], z_index: 1000, animation_offset_seconds: 0,
        },
      };
      const response = await previewCreationTaskExactEdit(taskId, input, { draftOnly: true });
      const result = await resolveCreationTaskMediaResponse(taskId, response, "edit_preview", {
        baseVersionId: workspace.task.current_timeline_version_id,
        signal, onUpdate: job => { if (!signal.aborted) setNotice(job.status === "running" ? "正在准备动画…" : "正在核对动画准备结果…"); },
      });
      if (!signal.aborted) setPreview({ response: result, adoption: {
        proposalId: result.proposal.id, baseVersionId, overlayId, templateId: template.id, templateVersion: template.version,
      } });
    } catch (cause) {
      if (!signal.aborted) setError(editRejection(cause) ?? "暂时无法准备动画，请核对作品和开始位置后再试。");
    }
    finally { if (!signal.aborted) setBusy(false); }
  }
  async function confirm() {
    if (!preview || !scope || busy || pending || storageFailed) return;
    if (navigator.onLine === false) {
      setError("网络未连接。请恢复网络后再确认采用。");
      return;
    }
    const signal = lifetime.current!.signal;
    const original = preview.adoption;
    const key = adoptionKey(scope, taskId);
    setBusy(true); setError(null);
    try {
      const previous = readAdoption(key);
      if (previous) {
        setPending(previous);
        setPreview(null);
        setBusy(false);
        return;
      }
      localStorage.setItem(key, JSON.stringify(original));
    } catch {
      setStorageFailed(true);
      setBusy(false);
      return;
    }

    setPending(original);
    try {
      // The saved proposal binds its originating member and timeline on the server.
      const result = await confirmCreationTaskEdit(taskId, original.proposalId);
      if (signal.aborted) return;
      const resultScope = await readPreflightDraftScope();
      if (signal.aborted || !sameDraftScope(resultScope, scope)) return;
      if ("operation" in result && result.operation.status === "applied") {
        finishAdoption(key, original);
        setApplied(result.operation);
        setNotice(`已加入${isSticker ? "贴纸" : "动画"}图层。重新渲染后会进入成片，可从图文与动画中调整或撤销。`);
        onTaskUpdated?.();
      }
    } catch (cause) {
      if (signal.aborted) return;
      const rejected = editRejection(cause);
      if (rejected) {
        const resultScope = await readPreflightDraftScope().catch(() => null);
        if (!signal.aborted && resultScope && sameDraftScope(resultScope, scope)) {
          finishAdoption(key, original);
          setError(rejected);
        }
      }
    } finally {
      if (!signal.aborted) { setPreview(null); setBusy(false); }
    }
  }

  function finishAdoption(key: string, original: VisualAdoption) {
    try {
      if (readAdoption(key)?.proposalId === original.proposalId) localStorage.removeItem(key);
    } catch {
      // Reopening can still read the same proposal if the local marker remains.
    }
    setPending(null);
  }

  async function checkAdoption() {
    if (!pending || !scope || busy) return;
    const original = pending;
    const signal = lifetime.current!.signal;
    setBusy(true); setError(null);
    try {
      const currentScope = await readPreflightDraftScope();
      if (signal.aborted) return;
      if (!sameDraftScope(currentScope, scope)) {
        setError("当前成员或作品已变化，请重新打开作品核对。");
        return;
      }
      const path = `/api/creation-tasks/${encodeURIComponent(taskId)}/edits/${encodeURIComponent(original.proposalId)}/result`;
      const receipt = await creationPlanRequest<VisualAdoptionReceipt>(path, { signal });
      if (signal.aborted) return;
      const latest = await getCreationTaskWorkspace(taskId);
      if (signal.aborted) return;
      const resultScope = await readPreflightDraftScope();
      if (signal.aborted) return;
      if (!sameDraftScope(resultScope, scope)) {
        setError("当前成员或作品已变化，请重新打开作品核对。");
        return;
      }
      if (receipt.proposal_id !== original.proposalId || receipt.base_version_id !== original.baseVersionId
        || latest.task.id !== taskId || latest.task.workspace_id !== scope.workspaceId || !latest.montage) {
        setError("暂时无法核对这次添加与当前作品的关系，请重新查看结果。");
        return;
      }
      const key = adoptionKey(scope, taskId);
      const visible = hasAdoptedLayer(latest.montage, original);
      const result = receipt.result;
      if (receipt.status === "confirmed" && result && "operation" in result) {
        const { operation } = result;
        if (operation.status === "applied" && operation.operation_type === "EditGraphicOverlay"
          && operation.proposal_id === original.proposalId && operation.base_version_id === original.baseVersionId
          && operation.task_id === taskId && operation.workspace_id === scope.workspaceId && operation.result_version_id
          && hasAdoptedLayer(result.montage, original)
          && (visible || (latest.task.current_timeline_version_id
            && latest.task.current_timeline_version_id !== operation.result_version_id
            && latest.task.current_timeline_version_id !== original.baseVersionId))) {
          finishAdoption(key, original);
          setWorkspace(latest);
          if (visible) setApplied(operation);
          setNotice(visible ? "已查到这次添加，原图层在当前作品中。" : "已查到这次添加，当前版本已没有这个图层。");
          onTaskUpdated?.();
          return;
        }
      } else if ((receipt.status === "rejected" || receipt.status === "expired") && result === null && !visible) {
        finishAdoption(key, original);
        setWorkspace(latest);
        setNotice("这次修改已结束，当前作品没有加入这个图层。");
        return;
      }
      setError("暂时无法确认这次添加的结果。请稍后重新查看，避免重复添加。");
    } catch (cause) {
      if (!signal.aborted) setError(editRejection(cause) ?? "暂时无法查看这次添加的结果，请稍后重试。");
    } finally { if (!signal.aborted) setBusy(false); }
  }

  async function undo() {
    if (!applied || busy) return;
    const signal = lifetime.current!.signal;
    setBusy(true); setError(null);
    try {
      const latest = await getCreationTaskWorkspace(taskId);
      if (signal.aborted) return;
      await undoCreationTaskTimeline(taskId, { request_id: crypto.randomUUID(), target_operation_id: applied.id,
        expected_timeline_version_id: latest.task.current_timeline_version_id,
        expected_timeline_sequence: latest.task.timeline_sequence });
      if (signal.aborted) return;
      const restored = await getCreationTaskWorkspace(taskId);
      if (signal.aborted) return;
      setApplied(null); setWorkspace(restored);
      setNotice(`已撤销本次${isSticker ? "贴纸" : "动画"}采用，历史版本仍保留。`); onTaskUpdated?.();
    } catch { if (!signal.aborted) setError("暂时无法确认撤销结果。请先查看作品的当前版本。"); }
    finally { if (!signal.aborted) setBusy(false); }
  }
  return <section className={styles.catalogPreview} aria-label={name ? `采用${name}` : "采用动画"}>
    {templatePin && name ? <h3>{name} · 第{templatePin.version}版</h3> : null}
    {readIssue ? <div>
      <p role="alert">{readIssue.message}</p>
      {readIssue.retry ? <button type="button" onClick={() => setReadAttempt(value => value + 1)}>重读资源与作品</button> : null}
    </div> : !workspace || !template ? <p role="status">正在读取作品和固定资源版本…</p> : null}
    {!applied ? <fieldset className={styles.adoptionFields} disabled={busy || !definition || !workspace || !scope || Boolean(pending) || storageFailed} onChange={() => setPreview(null)}>
      <legend>添加到当前作品</legend>
      <label>开始位置（秒）<input type="number" min={0} max={Math.max(0, duration - span)} step="0.01" value={start}
        onChange={event => { setStart(event.target.valueAsNumber); setPreview(null); }} /></label>
      {isSticker ? <>
        <label>显示时长（秒）<input type="number" min={.1} max={Math.max(0, duration - start)} step="0.1" value={stickerDuration} onChange={event => setStickerDuration(event.target.valueAsNumber)} /></label>
        <label>宽度（画面 %）<input type="number" min={5} max={100} value={Number((width * 100).toFixed(2))} onChange={event => setWidth(event.target.valueAsNumber / 100)} /></label>
        <label>水平位置（%）<input type="number" min={0} max={100} value={Number((x * 100).toFixed(2))} onChange={event => setX(event.target.valueAsNumber / 100)} /></label>
        <label>垂直位置（%）<input type="number" min={0} max={100} value={Number((y * 100).toFixed(2))} onChange={event => setY(event.target.valueAsNumber / 100)} /></label>
        <p>贴纸保持原比例。位置表示贴纸中心，从画面左侧、顶部开始计算；采用后仍可在图文与动画中调整。</p>
      </> : isFullFrameTransition
        ? <p>原始信号故障动画持续 {span || "0.6"} 秒，覆盖画面；放在切点附近，原镜头与声音保留。</p>
        : definition ? <p>动画持续 {span} 秒，保持原比例。加入后可在图文与动画中调整位置与大小。</p> : null}
      {!valid && definition ? <p>{isSticker ? "请检查贴纸时长、位置和宽度，显示区间不能超出作品。" : `请选取能完整放下 ${span} 秒动画的位置。`}</p> : null}
      <button type="button" disabled={!valid} onClick={() => void prepare()}>{busy ? "正在准备…" : "准备采用"}</button>
    </fieldset> : null}
    {storageFailed ? <p role="alert">暂时无法保留这次添加的记录。请重新打开作品核对后再添加。</p> : null}
    {pending ? <div>
      <p role="status">{busy ? "正在处理这次添加…" : "这次添加的结果还未核实。请先查看结果，避免重复添加。"}</p>
      <button type="button" disabled={busy} onClick={() => void checkAdoption()}>{busy ? "正在查看…" : "查看这次添加的结果"}</button>
    </div> : null}
    {preview && (!pending || busy) ? <div><p>{preview.response.proposal.summary}</p><button type="button" disabled={busy || Boolean(pending)} onClick={() => void confirm()}>确认加入{isSticker ? "贴纸" : "动画"}</button></div> : null}
    {applied ? <button type="button" disabled={busy} onClick={() => void undo()}>撤销本次采用</button> : null}
    {notice ? <p role="status">{notice}</p> : null}
    {error ? <p role="alert">{error}</p> : null}
  </section>;
}
