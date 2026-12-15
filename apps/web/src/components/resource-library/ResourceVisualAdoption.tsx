"use client";

import { useEffect, useRef, useState } from "react";
import { getCreationTaskWorkspace, previewCreationTaskExactEdit, confirmCreationTaskEdit, undoCreationTaskTimeline } from "@/lib/api/creation-tasks";
import { resolveCreationTaskMediaResponse } from "@/lib/api/task-media";
import { CreationPlanApiError } from "@/lib/api/creation-transport";
import { readVideoTemplateVersion, VideoTemplateRequestError } from "@/lib/video-template-api";
import type { CreationTaskWorkspace, CreationTaskEditPreviewResponse, CreationTaskEditOperation, VideoTemplate } from "@/lib/types";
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
    : <p role={error ? "alert" : "status"}>{error ?? "正在读取动画源码…"}</p>;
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
  const [preview, setPreview] = useState<CreationTaskEditPreviewResponse | null>(null);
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
    const controller = new AbortController(); lifetime.current = controller;
    setWorkspace(null);
    setTemplate(null);
    setReadIssue(null);
    void Promise.all([getCreationTaskWorkspace(taskId), readFixedTemplate(templateId, templateVersion)])
      .then(([work, value]) => { if (!controller.signal.aborted) { setWorkspace(work); setTemplate(value); } })
      .catch(cause => { if (!controller.signal.aborted) setReadIssue(adoptionReadIssue(cause)); });
    return () => controller.abort();
  }, [taskId, templateId, templateVersion, readAttempt]);
  const name = resource?.name ?? template?.name;
  const definition = template?.settings.visual;
  const duration = workspace?.montage?.duration_seconds ?? 0;
  const span = isSticker ? stickerDuration : definition?.duration_seconds ?? 0;
  const valid = !!definition && Number.isFinite(start) && start >= 0 && span >= .04 && start + span <= duration
    && width >= .05 && width <= 1 && x >= 0 && x <= 1 && y >= 0 && y <= 1;

  async function prepare() {
    if (!workspace || !template || !definition || !valid || busy) return;
    const signal = lifetime.current!.signal;
    setBusy(true); setError(null); setPreview(null); setNotice("");
    try {
      const latest = await getCreationTaskWorkspace(taskId);
      if (signal.aborted) return;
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
      const response = await previewCreationTaskExactEdit(taskId, {
        operation_type: "EditGraphicOverlay", overlay_action: "add", graphic_overlay: {
          kind: "template", id: crypto.randomUUID(), name: templatePin ? template.name : `${name} · v${resource?.version}`,
          template_id: template.id, template_version: template.version,
          definition: overlayDefinition,
          start_seconds: start, end_seconds: start + span, x, y, width,
          opacity: 1, keyframes: [], z_index: 1000, animation_offset_seconds: 0,
        },
      }, { draftOnly: true });
      const result = await resolveCreationTaskMediaResponse(taskId, response, "edit_preview", {
        baseVersionId: workspace.task.current_timeline_version_id,
        signal, onUpdate: job => { if (!signal.aborted) setNotice(job.status === "running" ? "正在准备动画…" : "正在核对动画准备结果…"); },
      });
      if (!signal.aborted) setPreview(result);
    } catch { if (!signal.aborted) setError("暂时无法准备动画，请核对作品和开始位置后再试。"); }
    finally { if (!signal.aborted) setBusy(false); }
  }
  async function confirm() {
    if (!preview || busy) return;
    if (navigator.onLine === false) {
      setError("网络未连接。请恢复网络后再确认采用。");
      return;
    }
    const signal = lifetime.current!.signal;
    setBusy(true); setError(null);
    try {
      const result = await confirmCreationTaskEdit(taskId, preview.proposal.id);
      if (signal.aborted) return;
      setPreview(null);
      if ("operation" in result && result.operation.status === "applied") {
        setApplied(result.operation); setNotice(`已加入${isSticker ? "贴纸" : "动画"}图层。重新渲染后会进入成片，可从图文与动画中调整或撤销。`);
      } else setNotice("采用请求已提交，请在作品运行记录中回查实际结果。");
      onTaskUpdated?.();
    } catch { if (!signal.aborted) setError("暂时无法确认动画是否已加入。请先在作品中查看图文与动画。"); }
    finally { if (!signal.aborted) setBusy(false); }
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
    {!applied ? <fieldset className={styles.adoptionFields} disabled={busy || !definition || !workspace} onChange={() => setPreview(null)}>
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
    {preview ? <div><p>{preview.proposal.summary}</p><button type="button" disabled={busy} onClick={() => void confirm()}>确认加入{isSticker ? "贴纸" : "动画"}</button></div> : null}
    {applied ? <button type="button" disabled={busy} onClick={() => void undo()}>撤销本次采用</button> : null}
    {notice ? <p role="status">{notice}</p> : null}
    {error ? <p role="alert">{error}</p> : null}
  </section>;
}
