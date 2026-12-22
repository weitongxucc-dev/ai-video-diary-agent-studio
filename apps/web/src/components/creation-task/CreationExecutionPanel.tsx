"use client";
import Link from "next/link";
import { CompositionTimingSummary } from "../CompositionTimingSummary";
import { PreviewVideo } from "./EditPreviewCard";
import { ExecutionQueueStatus } from "../ExecutionQueueStatus";
import { useEffect, useRef, useState } from "react";
import { HomeCardDialog } from "@/components/HomeCardDialog";
import { Button } from "@/components/ui/button";
import type { CreationTaskWorkspace as WorkspaceState, CreationExecutionPreview, CreationExecutionStatus } from "@/lib/types";
import type { SegmentVisualDecision, SegmentVisualDecisionLocator, CreationTaskStoryboardRegenerationReceipt } from "@/lib/types/creation-tasks";
import styles from "../CreationTaskWorkspace.module.css";
import editorUi from "../VideoEditor.module.css";
import { executionStageLabels } from './execution-labels';
import { CreationPlanApiError } from "@/lib/api";
import { getCreationTaskScriptSections } from "@/lib/api/creation-tasks";
import type { CreationTaskScriptSectionWindow } from "@/lib/types/creation-tasks";
import type { SourceMedia } from "@/lib/types/creation-plans";
import { formatSourceMediaRanges } from "./source-media-ranges";
import { InlineEditingDetails } from "./EditingStatusTray";

const stageLabels: Record<string, string> = { ...executionStageLabels, segment_video: "段落画面", segment_revision: "段落修改" };
const stepStatuses = new Map([
    ["running", "正在处理"], ["completed", "已完成"], ["reused", "沿用有效结果"],
    ["failed", "未完成"], ["pending", "待完成"], ["interrupted", "已中断"], ["cancelled", "已停止"],
]);
const failureImpacts = new Map([
    ["当前制作未完成，上游产物保留。", "此前已完成的结果仍保留。"],
    ["本次执行未完成，上游有效产物和已采用版本保留。", "此前已完成的结果和已采用的版本仍保留。"],
    ["当前阶段在下一个安全边界停止；此前有效产物保留。", "此前已完成的结果仍保留。"],
    ["制作输入已变化，未继续执行下游阶段。", "制作条件已变化，后续步骤尚未开始。"],
    ["本次执行单元未获设备许可；原作业、上游产物和已采用版本保留。", "这一步尚未开始，此前的结果和已采用的版本仍保留。"],
    ["当前阶段未领取许可，上游已完成结果和累计消耗已保存。", "这一步尚未开始，此前已完成的结果仍保留。"],
]);
const failureMessages = new Map([
    ["输出磁盘写入失败", "成片未能写入磁盘，请检查保存位置的可用空间。"],
    ["device_budget_unavailable", "这台电脑尚未完成制作准备，请先检查运行情况。"],
    ["请先完成当前作品的故事板资源准备，再继续原作业。", "请先完成这部作品的故事板制作准备，再继续。"],
    ["请先完成故事板资源准备，再继续原作业。", "请先完成故事板制作准备，再继续。"],
    ["请先完成人物口型资源准备，再继续原作业。", "请先完成人物口型的设备准备，再继续。"],
    ["请先完成人物组合 CPU 成片准备，再继续原作业。", "请先完成带人物成片的设备准备，再继续。"],
    ["完整配音已保存，按帧排入时间线需要更长的交付时长。请确认新的目标。", "完整配音已保存，请在配音页确认新的成片时长，再继续制作。"],
    ["成片产物不可用", "这次成片暂不可播放，请检查输出后再继续制作。"],
]);
const waitingMessages = new Map([
    ["设备资源正在处理其他工作。", "电脑正忙，正在等待制作。"],
    ["等待前一步或受许可执行能力就绪。", "等待前一步完成或设备就绪。"],
    ["当前成员或任务归属暂不能核实。", "暂不能确认当前成员可继续制作，请核对作品权限。"],
    ["当前任务授权已变化，请核对权限。", "当前任务授权已变化，请核对权限。"],
    ["文案或制作要求已变化，请重新确认。", "文案或制作要求已变化，请重新确认。"],
    ["等待指定开始时间。", "等待指定开始时间。"],
    ["当前不在选择的执行时段内。", "当前不在选择的执行时段内。"],
    ["暂不能确认设备是否空闲。", "暂不能确认设备是否空闲。"],
    ["设备有人正在播放、录音或编辑。", "设备有人正在播放、录音或编辑。"],
    ["暂不能确认设备资源是否足够。", "暂不能确认设备资源是否足够。"],
    ["本机资源检查尚未通过，正在等待满足制作条件。", "电脑暂未满足制作条件，仍在等待。"],
    ["等待下次可重试时间。", "等待下次可重试时间。"],
    ["设备恢复后等待重新核验。", "设备已恢复，正在等待再次核对。"],
    ["故事板仍有镜头等待确认；确认后点击继续制作。", "故事板仍有镜头等待确认；确认后点击继续制作。"],
    ["段落配音已保存，画面候选需要用户明确确认。", "段落配音已保存，请确认候选画面。"],
    ["画面采用已保存，原作业排队状态待回查。", "已保存所选画面，请查看原制作是否已安排。"],
]);
const blockerMessages = new Map([
    ["当前配音是本人录音，不能满足露脸目标与口型身份；请将露脸目标设为0，或改用与授权声音匹配的生成配音。",
        "本人录音仅支持纯素材成片。请将露脸比例设为 0%，或改用与授权声音匹配的生成配音。"],
    ["当前已有配音产物，但制作要求未选定授权声音版本；请选择授权声音后重新确认。",
        "已有配音。请选定获授权的声音版本，再确认制作要求。"],
    ["当前配音产物不可用或不再对应这版文案；请重新采用录音或选择已授权声音。",
        "当前配音不可用或不再对应这版文案。请重新采用录音或选择已授权声音。"],
    ["请先选择已授权声音，或保存并明确采用本人录音；本人录音仅支持纯素材成片。",
        "请先选择已授权声音，或保存并明确采用本人录音；本人录音仅支持纯素材成片。"],
]);

function templateSettingsSummary(settings: Record<string, unknown>) {
    const { fit_mode: fit, color_style: color, subtitle_style: subtitle } = settings;
    const framing = fit === "fill" ? "填满画面" : fit === "fit" ? "完整显示" : null;
    const adjustments = color && typeof color === "object"
        ? [["exposure", "曝光"], ["contrast", "对比度"], ["saturation", "饱和度"], ["temperature", "冷暖"]]
            .flatMap(([key, label]) => {
                const value = (color as Record<string, unknown>)[key];
                return typeof value === "number" && Number.isFinite(value) ? [`${label} ${value}`] : [];
            }) : [];
    const { position, font_size: fontSize } = subtitle && typeof subtitle === "object" ? subtitle as Record<string, unknown> : {};
    const subtitleSettings = [
        position === "top" ? "居上" : position === "middle" ? "居中" : position === "bottom" ? "居下" : null,
        typeof fontSize === "number" && Number.isFinite(fontSize) && fontSize > 0 ? `字号 ${fontSize}` : null,
    ].filter(Boolean);
    if (!framing && !adjustments.length && !subtitleSettings.length) return null;
    return <details><summary>查看模板中的具体设置</summary><dl>
        {framing ? <><dt>画面适配</dt><dd>{framing}</dd></> : null}
        {adjustments.length ? <><dt>调色</dt><dd>{adjustments.join(" · ")}</dd></> : null}
        {subtitleSettings.length ? <><dt>字幕样式</dt><dd>{subtitleSettings.join(" · ")}</dd></> : null}
    </dl></details>;
}

function SourceAudioInput({ input }: {
    input: NonNullable<CreationExecutionPreview["source_audio_input"]>;
}) {
    const sourceDuration = input.source_duration_seconds;
    const durationLimit = input.max_source_duration_seconds;
    const exceedsDuration = sourceDuration != null && durationLimit != null && sourceDuration > durationLimit;
    const durationDetails = <>
        {sourceDuration != null ? <p>最长原声原片 {sourceDuration} 秒。</p> : null}
        {durationLimit != null ? <p>设备已验证的原声原片时长上限为 {durationLimit} 秒。</p> : null}
        {exceedsDuration ? <p>原声原片超出设备已准备的时长。请按完整原片时长重新准备设备。</p>
            : sourceDuration == null || durationLimit == null ? <p>暂不能确认原声原片时长是否在设备上限内。</p> : null}
    </>;
    if (input.status === "unknown") {
        return <>
            {input.source_bytes != null ? <p>已核实原声输入 {input.source_bytes.toLocaleString("zh-CN")} 字节，需完成设备准备才能核对上限。</p>
                : <p>暂不能核实原声完整源文件的大小或当前音频输入上限。</p>}
            {durationDetails}
        </>;
    }
    const { source_bytes: bytes, max_input_bytes: limit, input_count: count, max_input_count: maxCount } = input;
    const exceedsBytes = (input.peak_batch_bytes ?? bytes) > limit;
    const exceedsCount = Math.min(count, 2) > maxCount;
    return <>
        <p>原声输入 {count} 路，共 {bytes.toLocaleString("zh-CN")} 字节 · 已核实上限 {maxCount} 路，{limit.toLocaleString("zh-CN")} 字节</p>
        {input.peak_batch_bytes != null && <p>分批处理原声，最大一批 {input.peak_batch_bytes.toLocaleString("zh-CN")} 字节。</p>}
        {exceedsBytes && <p>原声输入超出上限。缩短所选区间仍按整文件计量。可换用更小的源文件，或重新准备设备。</p>}
        {exceedsCount && <p>原声路数超出上限，请至少准备 2 路声音。</p>}
        {!exceedsBytes && !exceedsCount && !exceedsDuration && <p>原声输入大小和路数在已核实的上限内。</p>}
        {durationDetails}
    </>;
}

function RenderSpecification({ taskId, specification, sourceAudioInput, presenterRendering }: {
    taskId: string;
    specification: NonNullable<CreationExecutionPreview["render_specification"]>;
    sourceAudioInput: CreationExecutionPreview["source_audio_input"];
    presenterRendering: boolean;
}) {
    const { width_px: width, height_px: height, profile } = specification;
    const profileMessage = {
        missing: "这台设备尚未保存准备档。",
        stale: "已保存设备档与当前设备或画面工具不再匹配，或工具暂不可核对。",
        unknown: "暂不能核实适用于这次制作的画幅上限。",
    };
    let capacity;
    if (profile.status === "verified") {
        const { max_width_px: maxWidth, max_height_px: maxHeight } = profile;
        const longEdge = Math.max(maxWidth, maxHeight);
        const shortEdge = Math.min(maxWidth, maxHeight);
        const limit = presenterRendering ? `宽 ${maxWidth}、高 ${maxHeight}` : `长边 ${longEdge}、短边 ${shortEdge}`;
        const withinLimit = Math.min(width, height) > 0 && (presenterRendering
            ? width <= maxWidth && height <= maxHeight
            : Math.max(width, height) <= longEdge && Math.min(width, height) <= shortEdge);
        capacity = <>
            <p>已核对的画幅上限 {limit} 像素</p>
            <p>{!withinLimit
                ? "目标画幅超出已保存的设备档上限。"
                : "目标画幅在已保存的设备档上限内。"}制作仍需核对其他资源与执行条件。</p>
        </>;
    } else {
        capacity = <p>{profileMessage[profile.status]}</p>;
    }
    return <>
        <p>目标成片画幅 {width} × {height} 像素</p>
        {capacity}
        {sourceAudioInput && <SourceAudioInput input={sourceAudioInput} />}
        <p><Link href={`/settings?section=runtime&task_id=${encodeURIComponent(taskId)}`}>查看设备准备</Link></p>
    </>;
}

function ExecutionScriptWindow({ preview, onStale }: {
    preview: CreationExecutionPreview; onStale: (key: string) => void;
}) {
    const [open, setOpen] = useState(false);
    const [cursors, setCursors] = useState([0]);
    const [page, setPage] = useState<CreationTaskScriptSectionWindow | null>(null);
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [retry, setRetry] = useState(0);
    const after = cursors[cursors.length - 1];
    const { task_id: taskId, script_id: scriptId, script_updated_at: version, input_digest: digest } = preview;
    useEffect(() => {
        if (!open || scriptId === null || version === null) return;
        let active = true;
        setPage(null);
        setLoading(true);
        setError(null);
        void getCreationTaskScriptSections(taskId, scriptId, { after_ordinal: after, expected_updated_at: version }).then(value => {
            if (active) setPage(value);
        }).catch(cause => {
            if (!active) return;
            if (cause instanceof CreationPlanApiError && cause.status === 409) {
                onStale(`${taskId}:${digest}`);
                setError("文案版本已变化，旧页已清除；请重新核对文案和制作要求。");
            } else setError("暂时无法读取已确认文案，请重试读取原版本。");
        }).finally(() => { if (active) setLoading(false); });
        return () => { active = false; };
    }, [open, taskId, scriptId, version, digest, after, retry, onStale]);
    return <details className={styles.executionScript} onToggle={event => setOpen(event.currentTarget.open)}>
        <summary>这次使用的文案：{preview.script_title}<span>共 {preview.script_sections_total_count} 段</span></summary>
        {loading ? <p role="status">正在读取已确认文案…</p> : null}
        {error ? <p role="alert">{error}</p> : null}
        {page ? <>
            <p>当前显示第 {page.items[0]?.ordinal ?? 0}–{page.items.at(-1)?.ordinal ?? 0} 段，共 {page.total_count} 段。</p>
            {page.items.map(item => <p key={item.section.id}>第 {item.ordinal} 段 · {item.section.title}：{item.section.content}</p>)}
            <Button variant="outline" disabled={loading || cursors.length === 1} onClick={() => setCursors(current => current.slice(0, -1))}>上一页已确认文案</Button>
            <Button variant="outline" disabled={loading || page.next_after_ordinal === null} onClick={() => setCursors(current => [...current, page.next_after_ordinal!])}>下一页已确认文案</Button>
        </> : null}
        {error ? <Button variant="outline" disabled={loading} onClick={() => setRetry(value => value + 1)}>重试读取原版本文案</Button> : null}
    </details>;
}

export function CreationExecutionPanel({ taskReason, sourceMedia, voice, availableVoices, template, compositionDurationSeconds, preview, execution, busy, visualDecision, visualBusy = false, visualError, visualReadRequired = false, onReadVisualDecision, onAdoptVisualDecision, onCloseVisualDecision, storyboard, onRegenerateStoryboard, onReadStoryboard, compact = false, inlineDetails, onStart, onResume, onCancel, onOpenMontage, onRefreshPreview }: {
    sourceMedia?: SourceMedia | null;
    taskReason: string | null;
    taskStage: WorkspaceState["task"]["stage"];
    voice: WorkspaceState["plan"]["selected_voice"];
    availableVoices: WorkspaceState["available_voices"];
    template?: Pick<WorkspaceState["plan"], "template_id" | "template_version" | "template_settings">;
    compositionDurationSeconds?: number;
    preview: CreationExecutionPreview | null;
    execution: CreationExecutionStatus | null;
    busy: boolean;
    visualDecision?: SegmentVisualDecision | null; visualBusy?: boolean; visualError?: string | null; visualReadRequired?: boolean;
    onReadVisualDecision?: (locator: Pick<SegmentVisualDecisionLocator, 'job_id' | 'section_id'>, more?: boolean) => void;
    onAdoptVisualDecision?: (ids: string[]) => void; onCloseVisualDecision?: () => void;
    storyboard?: { busy: boolean; canSubmit: boolean; refreshPending: boolean; requestId: string | null;
        receipt: CreationTaskStoryboardRegenerationReceipt | null; error: string | null };
    onRegenerateStoryboard?: () => void;
    onReadStoryboard?: () => void;
    compact?: boolean;
    inlineDetails?: { open: boolean; onOpenChange: (open: boolean) => void; detailsContainer?: HTMLElement | null };
    onStart: () => void;
    onResume: () => void;
    onCancel: () => void;
    onOpenMontage: () => void;
    onRefreshPreview?: () => void;
}) {
    const [stalePreview, setStalePreview] = useState<string | null>(null);
    const previewKey = preview ? `${preview.task_id}:${preview.input_digest}` : null;
    const previewStale = stalePreview !== null && stalePreview === previewKey;
    const templateTiming = template?.template_id && template.template_version != null
      && template.template_settings?.composition_timing
      ? { version: template.template_version, timing: template.template_settings.composition_timing } : null;
    const storyboardStatus = storyboard?.receipt?.status;
    const storyboardMessage = storyboardStatus === "succeeded" ? "画面编排已更新，请检查候选后重新输出。"
      : storyboardStatus === "failed" ? "画面重排未完成，请检查上次操作结果。"
      : storyboardStatus === "interrupted" ? "画面重排已中断，请检查上次操作结果。"
      : storyboardStatus === "cancelled" ? "画面重排已取消。"
      : storyboardStatus === "running" ? "正在重新安排画面。"
      : storyboardStatus === "queued" ? "画面重排已安排，请等待开始。"
      : storyboard?.busy ? "正在提交或检查画面重排结果。"
      : "上次操作结果尚未核实，请先检查结果；不会重复提交。";
    const storyboardProblem = storyboard?.error ? storyboard.requestId
      ? "暂时无法确认上次画面重排结果，请检查上次操作结果。"
      : "暂时无法重新安排画面，请核对制作要求后再试。" : null;
    const storyboardControls = !sourceMedia && storyboard && onRegenerateStoryboard ? <section aria-label="重新安排画面" className={styles.workSection}>
      <Button variant="outline" disabled={busy || visualBusy || !storyboard.canSubmit} onClick={onRegenerateStoryboard} type="button">重新安排画面，保留配音</Button>
      <p>重新编排当前文案的镜头，保留原配音、字幕与图层；不会自动生成成片。</p>
      {storyboard.requestId ? <>
        <p role="status">{storyboardMessage}</p>
        <Button variant="outline" disabled={busy || storyboard.busy} onClick={onReadStoryboard} type="button">检查上次操作结果</Button>
      </> : null}
      {storyboard.refreshPending ? <p role="status">上次操作结果已取得，但当前任务尚未刷新；请先检查上次操作结果。</p> : null}
      {!compact && storyboardProblem ? <p role="alert">{storyboardProblem}</p> : null}
    </section> : null;
    const [dialogOpen, setDialogOpen] = useState(false);
    const detailsOpen = inlineDetails?.open ?? dialogOpen;
    const detailsTitle = sourceMedia ? "原片制作要求" : "制作文案与要求";
    const visualMedia = useRef<HTMLDivElement>(null);
    const [selected, setSelected] = useState<string[]>([]);
    useEffect(() => setSelected([]), [visualDecision?.job_id, visualDecision?.section_id, visualDecision?.decision_digest]);
    const locators = execution?.visual_decisions;
    const required = visualDecision?.required_confirmation_ids ?? [];
    const canAdopt = visualDecision?.status === 'waiting_for_user' && !visualDecision.adopted
        && required.length > 0 && required.every(id => selected.includes(id)) && !visualBusy && !busy && !visualReadRequired;
    const visualProblem = visualError ? visualReadRequired
        ? "暂时无法确认画面处理结果，请回查原决定。"
        : "暂时无法读取原画面安排，请重新查看。" : null;
    const visualControls = <>
      {locators && locators.items.length > 0 && <section className={styles.visualDecisionNotice} aria-label="段落画面待确认">
        <strong>{locators.items.every(item => item.adopted) ? "画面采用已保存，原作业待继续" : "配音已保留，画面待确认"}</strong><p>明确确认原候选后继续原作业，不会重新生成这段配音。</p>
        {locators.items.map(item => <Button key={`${item.job_id}:${item.section_id}`} variant="outline"
          disabled={visualBusy || busy} onClick={() => onReadVisualDecision?.(item)}>{item.section_title} · {item.adopted ? "查看已保存采用" : "查看画面"}</Button>)}
        {locators.truncated && <p>当前显示 {locators.items.length} / {locators.total_count} 项等待决定；处理后继续回读。</p>}
      </section>}
      {visualProblem && !visualDecision && <p role="alert">{visualProblem}</p>}
      {visualDecision && <HomeCardDialog kind="config" title={visualDecision.status === "planning_conflict" ? "画面安排暂时冲突" : visualDecision.decision_digest === null ? "原画面准备记录" : "确认段落画面"} onClose={() => { if (!visualBusy) onCloseVisualDecision?.(); }}
        footer={<><Button variant="ghost" disabled={visualBusy} onClick={onCloseVisualDecision}>关闭</Button>
          {visualDecision.decision_digest !== null && <Button disabled={!canAdopt} onClick={() => onAdoptVisualDecision?.(selected)}>确认画面并继续原作业</Button>}</>}>
        {visualDecision.decision_digest === null ? <>
          <p role={visualDecision.adopted ? "status" : "alert"}>{visualDecision.adopted
            ? "所需画面已准备，原制作可以继续。"
            : "画面安排未完成，请核对本段时长和可用素材，再回查原决定。"}</p>
          <p>{visualDecision.audio.persisted ? "原配音已保留，不会重新生成已就绪配音。" : "原配音保存状态尚未核实，不会自动重新配音。"}</p>
          {visualDecision.adopted ? <p>请查看原制作的进度。</p> : null}
        </> : <>
        <p>{visualDecision.audio.persisted ? "原配音已保存，本次只确认画面。" : "暂未核实原配音是否已保存，本次只确认画面。"}</p>
        {visualDecision.adopted && <p role="status">画面采用已保存；沿原作业查看排队与完成状态。</p>}
        {visualDecision.adopted && visualDecision.status !== 'stale' && !visualDecision.device_request_id &&
          <Button disabled={visualBusy || busy || visualReadRequired} onClick={() => onAdoptVisualDecision?.(visualDecision.confirmed_clip_ids)}>继续已采用的原作业</Button>}
        {visualDecision.status === 'stale' && <p role="alert">原候选或权限已变化，不能采用；请核对原作业，不自动重试。</p>}
        <div className={styles.visualCandidates} ref={visualMedia}>{visualDecision.candidate_clips.map((clip, index) => <article key={clip.id}>
          <PreviewVideo url={clip.preview_url} label={`画面 ${index + 1} 预览`} muted
            pauseOthers={current => visualMedia.current?.querySelectorAll<HTMLMediaElement>('video,audio').forEach(media => { if (media !== current) media.pause(); })} />
          <p>{clip.label}</p><small>源片段 {clip.source_start_seconds.toFixed(1)}–{clip.source_end_seconds.toFixed(1)} 秒；
            段内 {clip.timeline_start_seconds.toFixed(1)}–{clip.timeline_end_seconds.toFixed(1)} 秒</small>
          {required.includes(clip.id) ? <label><input type="checkbox" checked={selected.includes(clip.id)}
            disabled={visualBusy || visualDecision.adopted || visualDecision.status !== 'waiting_for_user'}
            onChange={event => setSelected(ids => event.target.checked ? [...ids, clip.id] : ids.filter(id => id !== clip.id))} />明确采用画面 {index + 1}</label> : <p>原画面已确认</p>}
        </article>)}</div>
        <p>已展示 {visualDecision.candidate_clips.length} / {visualDecision.candidate_total_count} 个候选；已明确确认 {selected.length} / {required.length} 个待决定画面。</p>
        {visualDecision.next_offset !== null && <Button variant="outline" disabled={visualBusy} onClick={() => onReadVisualDecision?.(visualDecision, true)}>查看更多原候选</Button>}
        </>}
        {visualProblem && <p role="alert">{visualProblem}</p>}
        <Button variant="ghost" disabled={visualBusy} onClick={() => onReadVisualDecision?.(visualDecision)}>回查原决定</Button>
      </HomeCardDialog>}
    </>;
    const selectedVoice = voice && preview?.requirements.selected_voice === voice.profile_id
        ? availableVoices.find(item => item.profile_id === voice.profile_id && item.version === voice.version) : null;
    const voiceLabel = selectedVoice?.person_display_name
        ? `${selectedVoice.person_display_name} · 已核对固定版本`
        : preview?.requirements.selected_voice ? "已选择声音参考" : "尚未选择";
    const job = execution?.job;
    const mediaQueue = execution?.media_queue;
    const backgroundWork = mediaQueue && mediaQueue.pending_count > 0
        ? mediaQueue.pending_operations.length === 1 && mediaQueue.pending_operations[0] === "audio_waveform"
            ? "音频波形尚未准备好。" : "还有后台处理尚未完成。"
        : null;
    const hasInitialExecutionControls = !job || job.kind === "creation_task_execution";
    const failedOrInterrupted = job?.status === "failed" || job?.status === "interrupted";
    const currentStage = execution?.current_stage;
    const picturePreparation = job?.status === "interrupted" && hasInitialExecutionControls
        && currentStage === "render" && !execution?.waiting_reason && !previewStale
        && preview?.task_id === execution?.task_id ? preview?.picture_preparation : null;
    const picturePreparationMessage = picturePreparation
        ? `请先完成 ${picturePreparation.overlay_count} 层图文与字幕的设备准备，再继续制作。`
        : null;
    const failureMessage = failedOrInterrupted && !picturePreparationMessage
        ? failureMessages.get(job.failure_reason ?? "")
            ?? (job.failure_reason?.startsWith("固定输入超出当前执行档：")
                ? "本次制作超出设备已准备的范围。请调整制作要求或重新准备设备后再核对。"
                : job.status === "interrupted" ? "制作中断，请核对上次处理结果。" : "这一步未完成，请核对制作要求和上次处理结果。")
        : job?.status === "cancelled" ? "制作已停止。" : null;
    const failureImpact = (failureMessage || picturePreparationMessage) && job?.impact ? failureImpacts.get(job.impact) : null;
    const currentStageLabel = currentStage && Object.hasOwn(stageLabels, currentStage) ? stageLabels[currentStage] : null;
    const waitingMessage = execution?.waiting_reason
        ? waitingMessages.get(execution.waiting_reason) ?? "暂不能确认等待原因。"
        : picturePreparationMessage;
    const continuationBlocker = preview && !preview.requirements.can_continue
        ? blockerMessages.get(preview.requirements.continuation_blocker ?? "")
            ?? (sourceMedia ? "暂不能开始制作，请重新核对原片和制作要求。" : "暂不能开始制作，请重新核对文案和制作要求。")
        : null;
    const waitingForUser = job?.status === "queued" && job.failure_reason === "waiting_for_user";
    const awaitingMontageConfirmation = hasInitialExecutionControls && waitingForUser && execution?.current_stage === "montage_plan" && Boolean(execution.waiting_reason);
    const resumeWaiting = hasInitialExecutionControls && waitingForUser && !execution?.waiting_reason && preview?.requirements.can_continue === true;
    const needsOutput = hasInitialExecutionControls && job?.status === "succeeded" && !execution?.video_ready;
    const active = job?.status === "queued" || job?.status === "running" || job?.status === "interrupted";
    const resumable = hasInitialExecutionControls && (resumeWaiting || needsOutput || job?.status === "failed" || job?.status === "cancelled" || job?.status === "interrupted");
    const statusText = locators?.items.some(item => !item.adopted) ? "等待画面确认" : locators?.items.some(item => item.adopted) ? "采用已保存，待继续原作业" : job?.status === "queued" ? "已排队" : job?.status === "running" ? "后台制作中"
        : job?.status === "failed" ? "制作停在失败步骤" : job?.status === "cancelled" ? "已在安全边界停止"
            : picturePreparationMessage ? "等待设备准备" : job?.status === "interrupted" ? "应用中断，等待继续"
                : job?.status === "succeeded" ? execution?.video_ready ? "成片已生成，等待检查" : "成片产物需要检查" : "等待开始";
    const resumeAction = resumable ? <Button className="modern-primary-button" disabled={busy || previewStale || !preview?.requirements.can_continue} onClick={onResume} type="button">
        {sourceMedia ? needsOutput ? "重新输出当前剪辑" : "继续原片制作" : needsOutput ? "确认以上文案和要求，仅重新输出当前剪辑" : "确认以上文案和要求，继续制作"}
    </Button> : null;
    const mixedSourceAudio = sourceMedia && "selections" in sourceMedia && sourceMedia.preserve_audio
        && sourceMedia.selections.some(clip => !clip.preserve_audio);
    const content = <section aria-label="连续制作" className={styles.workSection}>
    <div className={styles.operationHeading}><h2>{job ? "连续制作" : "制作要求"}</h2><span className={styles.stateBadge}>{statusText}</span></div>
    {needsOutput ? <p>{sourceMedia ? "沿用当前原片与剪辑，重新输出当前时间线。" : "沿用有效配音和故事板，重新输出当前时间线。"}</p> : null}
    {(!job || resumable || waitingForUser) && preview ? <>
      {sourceMedia ? <p>{"selections" in sourceMedia ? `按采用顺序制作 ${sourceMedia.selections.length} 个片段。` : `沿用原片 ${formatSourceMediaRanges(sourceMedia)}的当前剪辑。`}</p> : <ExecutionScriptWindow key={previewKey} preview={preview} onStale={setStalePreview}/>}
      {previewStale ? <p role="status">制作前览已过期，请重新核对文案和制作要求。{onRefreshPreview ? <Button variant="outline" disabled={busy} onClick={onRefreshPreview}>重新核对文案和制作要求</Button> : null}</p> : null}
      <section className={styles.executionRequirements} aria-label="这次制作要求">
        <p>画幅 {preview.requirements.aspect_ratio} · 目标时长 {preview.requirements.duration_target_seconds} 秒 · {preview.requirements.presenter_selection ? "指定单段出镜" : `露脸目标 ${preview.requirements.presenter_share_target}%`}</p>
        {!previewStale && preview.render_specification ? <RenderSpecification taskId={preview.task_id} specification={preview.render_specification} sourceAudioInput={preview.source_audio_input} presenterRendering={preview.requirements.presenter_share_target > 0} /> : null}
        {sourceMedia ? <p>{mixedSourceAudio ? "部分片段保留原声" : sourceMedia.preserve_audio ? "保留原声" : "不使用原声音轨"}</p> : <p>口型：{preview.requirements.lipsync_quality === "high" ? "高精度" : "较快档"} · {preview.narration_source?.source_kind === "recorded"
                ? `配音来源：本人录音 · 已采用 · ${preview.narration_source.duration_seconds.toFixed(1)} 秒`
                : preview.narration_source?.source_kind === "generated"
                    ? `配音来源：已生成 · ${preview.narration_source.duration_seconds.toFixed(1)} 秒`
                    : `声音：${voiceLabel}`}</p>}
        {templateSettingsSummary(preview.requirements.template_settings)}
      </section>
      {continuationBlocker ? <p role="status">{continuationBlocker}</p> : null}
      {!job ? <div className={styles.primaryAction}><button className="modern-primary-button" disabled={busy || previewStale || !preview.requirements.can_continue} onClick={onStart} type="button">{preview.requirements.can_continue ? sourceMedia ? "生成当前剪辑成片" : "确认以上文案和要求，开始制作" : "暂不能开始制作"}</button></div> : null}
    </> : null}
    {templateTiming ? <CompositionTimingSummary {...templateTiming} targetDurationSeconds={compositionDurationSeconds} /> : null}
    {job ? <div>
      {waitingMessage ? <p role="status">{waitingMessage}</p> : null}
      {!taskReason && failureMessage ? <p>{failureMessage}</p> : null}
      {!taskReason && failureImpact ? <p>{failureImpact}</p> : null}
      <details className={styles.traceDetails}><summary>步骤与后台记录</summary>
        <ExecutionQueueStatus status={job.status}
          currentStage={currentStage && Object.hasOwn(executionStageLabels, currentStage) ? currentStage : null}
          waitingReason={waitingMessage} statusUpdatedAt={execution?.status_updated_at ?? null}/>
        {backgroundWork ? <p>{backgroundWork}</p> : null}
        <ol>{execution?.stages.map((event, index) => <li key={`${event.at}-${index}`}>{Object.hasOwn(stageLabels, event.stage) ? stageLabels[event.stage] : "其他制作步骤"}：{stepStatuses.get(event.status) ?? "状态待核对"}</li>)}</ol>
      </details>
      {execution?.video_ready ? <p>成片可检查；{execution.cover_status === "ready" ? "封面已准备好。" : "尚未准备封面，可单独制作或选择封面。"}</p> : null}
      {needsOutput ? <><p>原成片不再对应当前时间线，请先核对以上文案和制作要求，再确认重新输出。</p><div className={styles.primaryAction}><button className="modern-primary-button" disabled={busy || visualBusy} onClick={onOpenMontage} type="button">查看剪辑与已有产物</button></div></> : null}
      {hasInitialExecutionControls && active && job.status !== "interrupted" ? <button className={styles.secondaryButton} disabled={busy || visualBusy} onClick={onCancel} type="button">停止制作</button> : null}
      {awaitingMontageConfirmation ? <Button variant="outline" disabled={busy || visualBusy} onClick={onOpenMontage} type="button">审核镜头</Button> : null}
      {compact ? null : resumeAction}
    </div> : null}
  </section>;
    if (!compact)
        return <>{content}{storyboardControls}{visualControls}</>;
    const detailsBody = <div className={styles.productionDetails}>{content}{storyboardControls}</div>;
    const detailsAction = job ? "查看制作详情" : "核对制作要求";
    return <>
    <section data-production-summary aria-label="制作状态" className={editorUi.productionSummary}>
      <div>{job && job.status !== "succeeded" ? <strong>连续制作 · {statusText}{currentStageLabel ? ` · ${currentStageLabel}` : ""}</strong> : !job ? <strong>制作要求</strong> : null}
        {waitingMessage ? <p>{waitingMessage}</p> : null}
        {failureMessage ? <p>{failureMessage}</p> : null}
        {needsOutput ? <p>原成片不再对应当前时间线，请核对文案和要求后重新输出。</p> : null}
      </div>
      {inlineDetails ? <InlineEditingDetails title={detailsTitle} actionLabel={detailsAction} closeLabel="收起制作详情" {...inlineDetails}>
        {() => <>{detailsBody}{resumeAction}</>}
      </InlineEditingDetails> : <button className={editorUi.button} type="button" aria-expanded={detailsOpen} aria-haspopup="dialog"
        onClick={() => setDialogOpen(true)}>{detailsAction}</button>}
      {awaitingMontageConfirmation && !detailsOpen ? <Button variant="outline" className={editorUi.button} disabled={busy || visualBusy} onClick={onOpenMontage} type="button">审核镜头</Button> : null}
      {resumable && !detailsOpen ? <Button className={editorUi.button} disabled={busy || visualBusy || previewStale || !preview?.requirements.can_continue} onClick={onResume} type="button">
        {sourceMedia ? needsOutput ? "重新输出当前剪辑" : "继续原片制作" : resumeWaiting ? "继续制作" : needsOutput ? "确认以上文案和要求，仅重新输出当前剪辑" : "确认以上文案和要求，继续制作"}
      </Button> : null}
      {hasInitialExecutionControls && active && job?.status !== "interrupted" && !detailsOpen ? <button className={editorUi.button} type="button" disabled={busy || visualBusy} onClick={onCancel}>停止制作</button> : null}
    </section>
    {storyboard?.requestId && !storyboard.receipt && !storyboardProblem ? <span role="status">原画面安排结果待核对</span> : null}
    {storyboardProblem ? <p role="alert">{storyboardProblem}</p> : null}
    {visualControls}
    {!inlineDetails && <HomeCardDialog kind="detail" title={detailsTitle} open={dialogOpen} onClose={() => setDialogOpen(false)} footer={<>
      <button type="button" onClick={() => setDialogOpen(false)}>收起制作详情</button>
      {resumeAction}
    </>}>
      {detailsBody}
    </HomeCardDialog>}
  </>;
}
