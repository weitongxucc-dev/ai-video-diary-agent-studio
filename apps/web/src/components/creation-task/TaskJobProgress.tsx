"use client";
import { WorkspaceAudio, WorkspaceVideo } from "../workbench/WorkspaceMedia";
import { useWorkspacePage } from "../workbench/context";
import type { TaskMediaJob, TaskMediaJobPage, TaskMediaResultMap } from "@/lib/types";
import NextImage from "next/image";
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode, type MouseEvent, type RefObject } from "react";
import { HomeCardDialog } from "@/components/HomeCardDialog";
import { apiUrl, ApiRequestError, CreationPlanApiError, getAssistantConversation, listCreationTaskMediaJobs, taskMediaJobMatchesContext, cancelCreationTaskMediaJob, taskMediaJobLabel, getTaskJobProgress } from "@/lib/api";
import type { CreationTask, JobProgress, TaskJobProgress } from "@/lib/types";
import styles from "../CreationTaskWorkspace.module.css";
import { creationTaskRepairAction } from "@/lib/creation-task-status";
import { formatDuration, jobStatusLabel, jobKindLabel } from './execution-labels';
import { originalProductionJob, originalProductionJobForDiagnostics, type OriginalProductionJob } from './assistant-result-location';
import { Button } from '../ui/button';
import { Activity } from 'lucide-react';
import { createPortal } from 'react-dom';
import { useActiveEditorDock } from '../workbench/EditorDock';
import { PreviewResourceWait } from './PreviewResourceWait';
import { InlineEditingDetails } from './EditingStatusTray';
import { readCreationTaskNativeOperations, readCreationTaskNativeArtifact, type SourceClipCutResult } from '@/lib/api/task-media';
import { CutOutput } from "./SourceClipCut";
import { MediaVisibilityContext } from "../ui/media-visibility";
import { GraphicSourcePreview } from "../GraphicSourcePreview";
import type { CreationTaskNativeArtifact, CreationTaskNativeOperations } from '@/lib/types/creation-tasks';

export function NativeOperationsPanel({taskId,adoptedRefs,onPreviewImage,canPrepare}:{taskId:string;adoptedRefs:string[];
    onPreviewImage:(artifact:CreationTaskNativeArtifact)=>void;canPrepare:boolean}) {
    const viewActive=useWorkspacePage()?.active ?? true;
    const [historyOpen,setHistoryOpen]=useState(false);
    const [page,setPage]=useState<CreationTaskNativeOperations|null>(null),[offset,setOffset]=useState(0);
    const [error,setError]=useState<string|null>(null),[retry,setRetry]=useState(0);
    const [selected,setSelected]=useState<CreationTaskNativeArtifact|null>(null),[url,setUrl]=useState<string|null>(null);
    const [previewError,setPreviewError]=useState<string|null>(null);
    useEffect(()=>{
        if (!viewActive) return;
        const controller=new AbortController();let reading=false;
        async function read() {
            if (reading) return;reading=true;
            try {
                const value=await readCreationTaskNativeOperations(taskId,offset,controller.signal);
                if (!controller.signal.aborted) {
                    if (value.task_id!==taskId) throw new Error('Unexpected work products');
                    setPage(value);setError(null);
                }
            } catch {if (!controller.signal.aborted) setError('暂时无法读取工作产物。');}
            finally {reading=false;}
        }
        void read();const timer=setInterval(()=>void read(),5000);
        return ()=>{controller.abort();clearInterval(timer);};
    },[taskId,offset,retry,viewActive]);
    useEffect(()=>{
        setUrl(null);setPreviewError(null);
        if (!selected || !viewActive) return;
        const controller=new AbortController();let objectUrl:string|null=null;
        void readCreationTaskNativeArtifact(taskId,selected.artifact_id,controller.signal).then(blob=>{
            if (controller.signal.aborted) return;
            objectUrl=URL.createObjectURL(blob);setUrl(objectUrl);
        }).catch(()=>{if (!controller.signal.aborted) setPreviewError('暂时无法打开此产物，可重新选择预览。');});
        return ()=>{controller.abort();if (objectUrl) URL.revokeObjectURL(objectUrl);};
    },[taskId,selected,viewActive]);
    const current=page?.task_id===taskId?page:null;
    if (!error && (!current || current.total_count===0)) return null;
    const statuses:Record<string,string>={queued:'等待执行',waiting:'等待资源',running:'正在执行',succeeded:'执行成功',failed:'执行失败',cancel_requested:'正在停止',cancelled:'已取消',interrupted:'已中断'};
    return <section aria-label="任务执行与工作产物">
        {error?<p role="alert">{error}<Button variant="outline" onClick={()=>setRetry(value=>value+1)}>重新读取产物</Button></p>:null}
        <Button variant="ghost" aria-haspopup="dialog" aria-expanded={historyOpen} onClick={()=>setHistoryOpen(true)}>工作产物与执行记录{current ? ` · ${current.total_count} 条` : ""}{current?.items.some(item=>['failed','interrupted'].includes(item.status)) ? " · 记录含失败或中断" : ""}</Button>
        <HomeCardDialog kind="detail" title="工作产物与执行记录" open={historyOpen} onClose={()=>setHistoryOpen(false)}>
        <div className={styles.sectionHeading}><span>工作产物候选</span><Button variant="outline" onClick={()=>setRetry(value=>value+1)}>刷新产物</Button></div>
        {selected?<div className={styles.segmentVideoPreview}>
            {url && selected.media_type.startsWith('image/')?<NextImage unoptimized width={640} height={360} style={{width:'100%',height:'auto',objectFit:'contain'}} src={url} alt="实际登记的工作产物候选"/>:null}
            {url && selected.media_type.startsWith('video/')?<WorkspaceVideo controls preload="metadata" src={url} aria-label="实际登记的视频候选"/>:null}
            {url && selected.media_type.startsWith('audio/')?<WorkspaceAudio controls preload="metadata" src={url} aria-label="实际登记的音频候选"/>:null}
            {!url && !previewError?<p role="status">正在读取原产物…</p>:null}{previewError?<p role="alert">{previewError}</p>:null}
            <p>{adoptedRefs.includes(selected.source_ref)?'已在当前时间线使用；最终合成状态另行核对':'当前是登记候选，尚未采用'}</p>
        </div>:null}
        <div className={styles.segmentProductionList}>{current?.items.map(item=><article key={item.job_id}>
            <strong>{item.operation==='register_task_artifacts'?'产物登记':item.operation==='native_task_file'?'工作文件':'工作产物'} · {Object.hasOwn(statuses,item.status)?statuses[item.status]:'状态待确认'}</strong>
            {item.status === "queued" && item.waiting_reason === "当前设备正在完成其他制作任务"
              ? <p>电脑正忙，完成当前制作后将继续。</p> : null}
            {item.status === "failed" && item.failure_reason === "输出文件内容与登记摘要不一致"
              ? <p>文件内容已变化，请先核对原文件。</p> : null}
            {item.artifacts.map(artifact=><div key={artifact.artifact_id}>
                <p>{artifact.media_type.startsWith('image/')?'图片':artifact.media_type.startsWith('video/')?'视频':artifact.media_type.startsWith('audio/')?'音频':'文件'} · {(artifact.size_bytes/1024).toFixed(1)} KB</p>
                {/^(image|video|audio)\//.test(artifact.media_type)?<Button variant="outline" onClick={()=>setSelected(artifact)}>预览候选</Button>:null}
                {artifact.media_type.startsWith('image/')?<Button variant="outline" disabled={!canPrepare} title={canPrepare?'准备原作品中的图片图层':'当前作品时间线尚未准备完成'} onClick={()=>onPreviewImage(artifact)}>准备图片图层</Button>:null}
                {adoptedRefs.includes(artifact.source_ref)?<span>已在当前时间线使用</span>:<span>登记候选</span>}
            </div>)}
        </article>)}</div>
        {current && (current.offset>0 || current.truncated)?<div><p>当前显示 {current.offset+1}–{current.offset+current.items.length} / {current.total_count} 条</p><Button variant="outline" disabled={offset===0} onClick={()=>setOffset(Math.max(0,offset-30))}>上一页</Button><Button variant="outline" disabled={!current.truncated} onClick={()=>setOffset(offset+30)}>下一页</Button></div>:null}
        </HomeCardDialog>
    </section>;
}
function formatJobTimes(job: JobProgress) {
    return `自创建经过 ${formatDuration(job.since_created_seconds ?? null)} · 最近一次启动后 ${formatDuration(job.elapsed_seconds)}`;
}

function editRecovery(job: JobProgress) {
    if (job.missing_device_request || (job.status !== "failed" && job.status !== "cancelled")) return null;
    if (job.kind === "creation_task_person_edit" && job.failure_reason === "人物授权已失效") {
        return "人物授权已失效。请在人物与声音中核对授权，再重新预览。";
    }
    if (job.kind === "creation_task_narration_edit" && job.failure_reason === "配音来源已失效") {
        return "配音来源已失效。请检查配音使用的声音和授权，再重新预览。";
    }
    return null;
}

function jobStatus(job: JobProgress) {
    if (job.missing_device_request) return "暂时无法确认处理状态";
    const label = jobStatusLabel(job.status);
    return label === job.status ? "状态待确认" : label;
}

export function OriginalJobDetails({ target, diagnostics = false }: { target: OriginalProductionJob; diagnostics?: boolean }) {
    const [retry, setRetry] = useState(0);
    const [receipt, setReceipt] = useState<{
        target: OriginalProductionJob; retry: number;
        result: { job: JobProgress; proof: OriginalProductionJob } | { message: string };
    } | null>(null);

    useEffect(() => {
        const controller = new AbortController();
        const publish = (result: NonNullable<typeof receipt>["result"]) => {
            if (!controller.signal.aborted) setReceipt({ target, retry, result });
        };
        async function read() {
            try {
                const conversation = await getAssistantConversation(target.conversationId, controller.signal);
                if (controller.signal.aborted) return;
                const proof = (diagnostics ? originalProductionJobForDiagnostics : originalProductionJob)(conversation, target.turnId);
                if (!proof || proof.jobId !== target.jobId || proof.conversationId !== target.conversationId
                    || proof.taskId !== target.taskId || proof.workspaceId !== target.workspaceId) {
                    publish({ message: "本轮的原作业记录已无法核验。" });
                    return;
                }
                const progress = await getTaskJobProgress(target.taskId);
                const job = progress.task_id === target.taskId
                    ? progress.items.find(item => item.id === target.jobId && item.kind === "creation_task_execution") : null;
                publish(job ? { job, proof } : { message: "这次的原作业已找不到，或你已无权查看。" });
            } catch (cause) {
                const status = cause instanceof ApiRequestError || cause instanceof CreationPlanApiError ? cause.status : null;
                if (status === 401 || status === 403) publish({ message: "当前成员已无权查看这次的原作业。" });
                else if (status === 404) publish({ message: "这次的原作业已找不到，或你已无权查看。" });
                else publish({ message: "暂时无法读取这次的原作业，请重读记录。" });
            }
        }
        void read();
        return () => controller.abort();
    }, [target, retry, diagnostics]);

    const result = receipt?.target === target && receipt.retry === retry ? receipt.result : null;
    return <section className={styles.runStatusCard} aria-label="本次作业">
      <h3>本次作业</h3>
      {!result ? <p role="status">正在读取这次的原作业…</p> : "message" in result
        ? <p role="alert">{result.message}</p> : <>
          <p>{jobKindLabel(result.job.kind)} · {jobStatus(result.job)}{!result.job.missing_device_request ? ` · 进度 ${result.job.progress}%` : ""}</p>
          <p className={styles.runEstimate}>{formatJobTimes(result.job)} · 更新于 <time dateTime={result.job.updated_at}>{new Date(result.job.updated_at).toLocaleString("zh-CN")}</time></p>
          {result.job.status === "succeeded" && result.proof.outputNotChecked ? <p>本次成片已生成，原对话尚无完整的助手抽查结论。</p> : null}
          {diagnostics ? <details><summary>作业与版本标识</summary><p style={{overflowWrap:"anywhere"}}>原作业：{result.job.id}</p>
            {result.proof.versionId ? <p style={{overflowWrap:"anywhere"}}>原交付版本：{result.proof.versionId}</p> : null}
          </details> : null}
        </>}
      <Button variant="ghost" type="button" disabled={!result} onClick={() => setRetry(value => value + 1)}>重读作业记录</Button>
    </section>;
}

/**
 * 作业进度读后台已经落库的作业行：重开应用读到同一批记录，页面关闭不改变它们。
 * 作业还在排队或执行时按固定间隔重新读取，结束后停止；切换任务时丢弃旧结果。
 * 读不到就明说并给出重试，不静默当成没有作业。
 */
export function JobProgressPanel({ graphicEditor, task, taskId, refreshToken, pendingEditJobId, onEditSettled, showLiveStatus, mediaJob, onCancelMedia, selectedRefs, appliedGraphicRefs = [], restoreBusy, onRestoreMedia, restoredProposal, onCloseRestoredProposal, recoveredMedia, originalJob, onCloseOriginalJob, detailsAnchor, inlineDetailsContainer }: {
    selectedRefs: string[];
    originalJob?: OriginalProductionJob | null;
    onCloseOriginalJob?: () => void;
    detailsAnchor?: RefObject<HTMLButtonElement | null>;
    appliedGraphicRefs?: string[];
    restoreBusy: boolean;
    onRestoreMedia: (job: TaskMediaJob, signal?: AbortSignal) => void;
    restoredProposal?: ReactNode;
    onCloseRestoredProposal?: () => void;
    recoveredMedia: {
        job: TaskMediaJob;
        result: TaskMediaResultMap[keyof TaskMediaResultMap];
    } | null;
    graphicEditor: ReactNode;
    mediaJob: TaskMediaJob | null;
    onCancelMedia: () => void;
    showLiveStatus: boolean;
    task: CreationTask;
    taskId: string;
    refreshToken: string;
    pendingEditJobId: string | null;
    onEditSettled: (jobId: string, status: string) => Promise<void>;
    inlineDetailsContainer?: HTMLElement | null;
}) {
    const viewActive = useWorkspacePage()?.active ?? true;
    const toolsHost = useActiveEditorDock("tools");
    const settledCallback = useRef(onEditSettled);
    settledCallback.current = onEditSettled;
    const [progress, setProgress] = useState<TaskJobProgress | null>(null);
    const [readError, setReadError] = useState<string | null>(null);
    const [retryTick, setRetryTick] = useState(0);
    const [detailsOpen, setDetailsOpen] = useState(false);
    const showsProposal = detailsOpen && !originalJob && Boolean(restoredProposal);
    const recoveryRead = useRef<AbortController | null>(null);
    const recoveryPosition = useRef<{ button: HTMLButtonElement; scrollTop: number } | null>(null);
    const detailsContent = useRef<HTMLDivElement>(null);
    const recoveryHeading = useRef<HTMLHeadingElement>(null);
    const proposalContent = useRef<HTMLDivElement>(null);
    const proposalWasVisible = useRef(false);
    const localAnchor = useRef<HTMLButtonElement | null>(null);
    const anchor = detailsAnchor ?? localAnchor;
    const openDetails = (event: MouseEvent<HTMLButtonElement>) => {
        anchor.current = event.currentTarget;
        onCloseOriginalJob?.();
        setDetailsOpen(true);
    };
    const closeDetails = () => {
        if (showsProposal) {
            if (!restoreBusy) onCloseRestoredProposal?.();
            return;
        }
        recoveryRead.current?.abort();
        setDetailsOpen(false);
        onCloseOriginalJob?.();
    };
    const [mediaPage, setMediaPage] = useState<TaskMediaJobPage | null>(null);
    const [mediaReadError, setMediaReadError] = useState<string | null>(null);
    const [mediaCursor, setMediaCursor] = useState<string | null>(null);
    const [mediaRetry, setMediaRetry] = useState(0);
    const [mediaLoading, setMediaLoading] = useState(false);
    const detailsScrollBody = useCallback(() => {
        return inlineDetailsContainer === undefined
            ? detailsContent.current?.parentElement
            : inlineDetailsContainer?.closest<HTMLElement>("[data-editing-status-scroll]");
    }, [inlineDetailsContainer]);
    function restore(item: TaskMediaJob, event: MouseEvent<HTMLButtonElement>) {
        if (item.result_kind !== "edit_preview") {
            onRestoreMedia(item);
            return;
        }
        recoveryRead.current?.abort();
        const controller = new AbortController();
        recoveryRead.current = controller;
        recoveryPosition.current = { button: event.currentTarget, scrollTop: detailsScrollBody()?.scrollTop ?? 0 };
        onRestoreMedia(item, controller.signal);
    }
    useLayoutEffect(() => {
        if (!viewActive || !detailsOpen || originalJob) return;
        return () => recoveryRead.current?.abort();
    }, [viewActive, detailsOpen, originalJob]);
    useLayoutEffect(() => {
        if (!viewActive || !detailsOpen || originalJob) return;
        const scrollBody = detailsScrollBody();
        if (showsProposal && !proposalWasVisible.current) {
            if (scrollBody) {
                scrollBody.scrollTop = 0;
                const section = proposalContent.current?.parentElement;
                if (inlineDetailsContainer && section) {
                    const header = scrollBody.querySelector(":scope > header");
                    scrollBody.scrollTop = Math.max(0, section.getBoundingClientRect().top
                        - scrollBody.getBoundingClientRect().top - (header?.getBoundingClientRect().height ?? 0));
                }
            }
            proposalContent.current?.focus({ preventScroll: true });
        } else if (!showsProposal && proposalWasVisible.current && !restoreBusy) {
            const position = recoveryPosition.current;
            const button = position?.button;
            if (scrollBody && position) scrollBody.scrollTop = position.scrollTop;
            (button?.isConnected && !button.disabled ? button : recoveryHeading.current)?.focus({ preventScroll: true });
            recoveryPosition.current = null;
        } else {
            return;
        }
        proposalWasVisible.current = showsProposal;
    }, [viewActive, detailsOpen, originalJob, showsProposal, restoreBusy, inlineDetailsContainer, detailsScrollBody]);
    useEffect(() => {
        if (!originalJob) return;
        setDetailsOpen(false);
        proposalWasVisible.current = false;
    }, [originalJob]);
    useEffect(() => {
        if (originalJob && restoredProposal) onCloseRestoredProposal?.();
    }, [originalJob, restoredProposal, onCloseRestoredProposal]);
    useEffect(() => {
        if (!viewActive || !detailsOpen || originalJob)
            return;
        const controller = new AbortController();
        setMediaLoading(true);
        setMediaReadError(null);
        void listCreationTaskMediaJobs(taskId, mediaCursor, controller.signal).then(page => {
            if (!controller.signal.aborted) {
                setMediaPage(page);
                setMediaLoading(false);
            }
        }).catch(() => {
            if (!controller.signal.aborted) {
                setMediaReadError("暂时无法读取预览记录。");
                setMediaLoading(false);
            }
        });
        return () => controller.abort();
    }, [viewActive, taskId, detailsOpen, originalJob, mediaCursor, mediaRetry]);
    useEffect(() => {
        if (!viewActive) return;
        let active = true;
        let timer: number | undefined;
        setReadError(null);
        async function read() {
            window.clearTimeout(timer);
            try {
                const result = await getTaskJobProgress(taskId);
                if (!active || result.task_id !== taskId)
                    return;
                setProgress(result);
                setReadError(null);
                const edit = result.items.find(item => item.id === pendingEditJobId);
                if (edit && ["succeeded", "failed", "cancelled"].includes(edit.status)) {
                    await settledCallback.current(edit.id, edit.status);
                    if (!active)
                        return;
                }
                // 只有还在排队或执行的作业才继续读；结束或失败后停止轮询。
                const status = result.current?.status;
                if (status === "queued" || status === "running" || status === "interrupted" || edit?.status === "queued" || edit?.status === "running" || edit?.status === "interrupted") {
                    timer = window.setTimeout(() => void read(), 2500);
                }
            }
            catch {
                if (!active)
                    return;
                setReadError("暂时无法更新作业状态。");
            }
        }
        void read();
        return () => { active = false; window.clearTimeout(timer); };
        // 开始/重试制作后作业事实会变，重新读一次；空态不会一直轮询。
    }, [viewActive, taskId, refreshToken, retryTick, pendingEditJobId]);
    async function cancelCurrentMedia() {
        if (!progress?.current)
            return;
        try {
            await cancelCreationTaskMediaJob(taskId, progress.current.id);
            setRetryTick(value => value + 1);
        }
        catch {
            setReadError("暂时无法确认媒体处理是否已取消。");
        }
    }
    const recoveryCandidates = mediaPage?.items.filter(item => taskMediaJobMatchesContext(item, task.current_timeline_version_id, selectedRefs)) ?? [];
    const recoveredInList = !mediaLoading && !mediaReadError && recoveredMedia?.job.result_kind === "graphic_source"
      && recoveryCandidates.some(item => item.job_id === recoveredMedia.job.job_id && item.status === "succeeded" && item.result);
    const current = progress?.current ?? null;
    const inlineDetails = inlineDetailsContainer !== undefined;
    const editHelp = current && editRecovery(current);
    const history = progress?.items.filter(item => item.id !== current?.id) ?? [];
    const live = !current?.missing_device_request && (current?.status === "running" || current?.status === "queued");
    const detailsBody = <>
      <div ref={detailsContent} hidden={showsProposal}>
      <MediaVisibilityContext.Provider value={viewActive && detailsOpen && !showsProposal}>
      {readError && detailsOpen ? <p role="alert" className={styles.jobRefreshError}>{readError} <button onClick={() => setRetryTick(value => value + 1)} type="button">重读作业状态</button></p> : null}
      <section aria-label="可恢复的媒体预览">
        <h3 ref={recoveryHeading} tabIndex={-1}>恢复媒体预览</h3>
        {mediaLoading ? <p role="status">正在读取预览记录…</p> : null}
        {mediaReadError ? <div role="alert"><span>{mediaReadError}</span><button type="button" onClick={() => setMediaRetry(value => value + 1)}>重读预览记录</button></div> : null}
        {!mediaLoading && !mediaReadError && mediaPage ? <>
          {recoveryCandidates.length ? <ol className={styles.mediaRecoveryList}>{recoveryCandidates.map(item => {
            const restoreButton = <Button variant="outline" type="button" disabled={restoreBusy} onClick={event => restore(item, event)}>
              {item.result_kind === "media_output" ? "读取这次输出" : "恢复这次预览"}
            </Button>;
            if (item.result_kind === "graphic_source" && item.status === "succeeded" && item.result) {
              const restored = recoveredMedia?.job.job_id === item.job_id;
              const source = (restored ? recoveredMedia.result : item.result) as TaskMediaResultMap["graphic_source"];
              return <li key={item.job_id}><RecoveredGraphicSource key={source.artifact_id} taskId={taskId} source={source}
                graphicEditor={restored && recoveredMedia.job.base_version_id === task.current_timeline_version_id ? graphicEditor : null}
                restored={restored} applied={appliedGraphicRefs.includes(source.source_ref)} restore={restoreButton} createdAt={item.created_at}/></li>;
            }
            return <li key={item.job_id}>
              <span>{({ edit_preview: "修改预览", audio_listen: "音频试听", waveform: "音频波形", recording: "本机录音", audio_source: "导入音频", graphic_source: "图片来源", observation: "输出检查", media_output: "媒体输出" })[item.result_kind]} · {taskMediaJobLabel(mediaJob?.job_id === item.job_id ? mediaJob : item)}</span>
              {restoreButton}
              <time className={styles.runEstimate} dateTime={item.created_at}>{new Date(item.created_at).toLocaleString("zh-CN")}</time>
            </li>;
          })}</ol> : <p>这一页没有符合当前版本与选择的预览记录。</p>}
          {mediaPage.next_cursor || mediaCursor ? <div className={styles.runActions}>
            {mediaPage.next_cursor ? <button type="button" onClick={() => setMediaCursor(mediaPage.next_cursor)}>查看更多预览记录</button> : null}
            {mediaCursor ? <button type="button" onClick={() => setMediaCursor(null)}>回到最新预览记录</button> : null}
          </div> : null}
        </> : null}
        {recoveredMedia && !recoveredInList ? (
          <RecoveredMediaResult taskId={taskId} job={recoveredMedia.job} result={recoveredMedia.result} appliedGraphicRefs={appliedGraphicRefs}
            graphicEditor={recoveredMedia.job.base_version_id === task.current_timeline_version_id ? graphicEditor : null} />
        ) : null}
      </section>
      <section className={styles.runStatusCard} aria-label="当前后台状态">
        <h3>当前状态</h3>
        {mediaJob ? <p>{taskMediaJobLabel(mediaJob)}</p> : null}
        {mediaJob?.resource_wait ? <PreviewResourceWait key={mediaJob.resource_wait.observation_id}
          receipt={mediaJob.resource_wait} /> : null}
        {current ? <p>{jobKindLabel(current.kind)} · {jobStatus(current)}{!current.missing_device_request ? ` · 进度 ${current.progress}%` : ""}</p> :
          !readError ? <p>{!progress ? "正在读取后台记录…" : progress.items.length ? "当前没有可追踪的后台作业。" : "这个任务还没有后台作业记录。"}</p> : null}
        {current ? <p className={styles.runEstimate}>{formatJobTimes(current)} · 更新于 <time dateTime={current.updated_at}>{new Date(current.updated_at).toLocaleString("zh-CN")}</time></p> : null}
        {live ? <p className={styles.runEstimate}>预计等待：{formatDuration(current.wait_estimate_seconds)} · 预计处理：{formatDuration(current.processing_estimate_seconds)}{current.wait_estimate_seconds === null && current.processing_estimate_seconds === null ? "（暂时无法预计）" : current.estimate_basis === "最近同类作业记录" ? "（依据：最近同类作业记录）" : ""}</p> : null}
        {live && current.kind === "creation_task_media" && current.id !== mediaJob?.job_id ? <div className={styles.runActions}><button type="button" onClick={() => void cancelCurrentMedia()}>取消媒体处理</button></div> : null}
        {editHelp ? <p role={current?.status === "failed" ? "alert" : "status"}>{editHelp}</p> :
        current && (current.status === "failed" || current.status === "interrupted") ? <div role="alert" className={styles.jobFailure} aria-label="当前作业失败信息"><strong>{current.status === "failed" ? "当前作业失败" : "当前作业已中断"}</strong>{current.impact === "当前版本未更新" ? <p>当前版本未更新。</p> : null}
          <p>{current.status === "failed" && current.repair_action
              ? creationTaskRepairAction(current.repair_action) : "请回到作品查看可用的处理操作。"}</p></div> : null}
      </section>
      {history.length > 0 ? <details><summary>查看历史作业（{history.length} 条）</summary><ol>{history.map(item => <li key={item.id}>{jobKindLabel(item.kind)} · {jobStatus(item)}{item.status === "failed" && item.failure_reason === "输出磁盘写入失败" ? " · 未能写入输出磁盘" : ""}{!item.missing_device_request ? ` · 进度 ${item.progress}%` : ""} · {formatJobTimes(item)} · 更新于 <time dateTime={item.updated_at}>{new Date(item.updated_at).toLocaleString("zh-CN")}</time></li>)}</ol></details> : null}
      <details className={styles.traceDetails}><summary>任务版本与时间</summary><p>版本 {task.timeline_sequence}</p><p>最近更新：<time dateTime={task.updated_at}>{new Date(task.updated_at).toLocaleString("zh-CN")}</time></p></details>
      </MediaVisibilityContext.Provider>
      </div>
      {showsProposal ? <div ref={proposalContent} tabIndex={-1} aria-label="修改提案"
        onEndedCapture={event => {
          // Chromium can release native control focus at the end of playback.
          const media = event.target;
          if (inlineDetails && media instanceof HTMLMediaElement &&
              (document.activeElement === document.body || document.activeElement === document.documentElement)) {
            event.currentTarget.focus({ preventScroll: true });
          }
        }}>{restoredProposal}</div> : null}
    </>;
    const details = inlineDetails && !originalJob
      ? <InlineEditingDetails title={showsProposal ? "修改提案" : "运行详情"} actionLabel="运行详情"
        closeLabel={showsProposal ? "返回运行详情" : "收起运行详情"} open={detailsOpen && !originalJob}
        onOpenChange={open => open ? setDetailsOpen(true) : closeDetails()} detailsContainer={inlineDetailsContainer}>
        {() => detailsBody}
      </InlineEditingDetails>
      : <HomeCardDialog kind="detail" title={showsProposal ? "修改提案" : "运行详情"} anchor={anchor} open={detailsOpen || Boolean(originalJob)} onClose={closeDetails}>
        {originalJob ? <OriginalJobDetails target={originalJob}/> : detailsBody}
      </HomeCardDialog>;
    return <section aria-label="作业进度" className={styles.jobProgress}>
    {mediaJob && mediaJob.status !== "succeeded" ? <span role="status">{taskMediaJobLabel(mediaJob)}{["queued", "running", "interrupted"].includes(mediaJob.status) ? <button type="button" onClick={onCancelMedia}>取消预览</button> : null}</span> : null}
    {showLiveStatus && live ? <span>{jobKindLabel(current.kind)} · {jobStatus(current)} · 进度 {current.progress}%</span> : showLiveStatus && (current?.status === "failed" || current?.status === "interrupted") ? <span>{current.status === "failed" ? "制作未完成" : "制作已中断"}，可打开运行详情查看。</span> : null}
    {readError && !detailsOpen ? <span role="status">{readError} <button className={styles.jobRetry} type="button" onClick={() => setRetryTick(value => value + 1)}>重新读取作业状态</button></span> : null}
    {inlineDetails ? details : <>{toolsHost && viewActive ? createPortal(<Button variant="ghost" aria-label="运行详情" aria-haspopup="dialog" aria-expanded={detailsOpen && !originalJob} onClick={openDetails}><Activity size={14} aria-hidden /><span>运行详情</span></Button>, toolsHost) : <button type="button" aria-haspopup="dialog" aria-expanded={detailsOpen && !originalJob} onClick={openDetails}>运行详情</button>}{details}</>}
  </section>;
}
export function RecoveredMediaResult({ taskId, graphicEditor, job, result, appliedGraphicRefs = [] }: {
    taskId: string;
    graphicEditor: ReactNode;
    job: TaskMediaJob;
    result: TaskMediaResultMap[keyof TaskMediaResultMap];
    appliedGraphicRefs?: string[];
}) {
    if (job.result_kind === "graphic_source") {
        const source = result as TaskMediaResultMap["graphic_source"];
        return <RecoveredGraphicSource key={`${taskId}:${source.artifact_id}`} taskId={taskId} source={source}
          graphicEditor={graphicEditor} applied={appliedGraphicRefs.includes(source.source_ref)}/>;
    }
    if (job.result_kind === "audio_listen")
        return <WorkspaceAudio aria-label="恢复的音频试听" controls preload="metadata" src={apiUrl((result as TaskMediaResultMap["audio_listen"]).audio_url)}/>;
    if (job.result_kind === "audio_source") {
        const source = result as TaskMediaResultMap["audio_source"];
        return <p role="status">已读取音频：{source.name} · {(source.duration_ms / 1000).toFixed(1)} 秒；尚未添加到音轨。</p>;
    }
    if (job.result_kind === "recording")
        return <p role="status">录音结果已读取；请在已有录音列表查看，尚未采用。</p>;
    if (job.result_kind === "waveform") {
        const wave = result as TaskMediaResultMap["waveform"];
        const stride = Math.max(1, Math.ceil(wave.peaks.length / 240));
        const points: string[] = [];
        for (let i = 0; i < wave.peaks.length; i += stride) {
            const peak = Math.max(...wave.peaks.slice(i, i + stride));
            const x = i / Math.max(1, wave.peaks.length) * 240;
            points.push(`M${x},${16 - peak * 15}V${16 + peak * 15}`);
        }
        return <div aria-label="恢复的音频波形"><svg viewBox="0 0 240 32" role="img" aria-label="实际音频波形"><path d={points.join(" ")} stroke="currentColor"/></svg><p>每个采样点覆盖 {wave.seconds_per_peak} 秒。</p></div>;
    }
    if (job.result_kind === "media_output") {
        const output = result as SourceClipCutResult;
        const cutUrl = `/api/creation-tasks/${encodeURIComponent(taskId)}/media-jobs/${encodeURIComponent(job.job_id)}`;
        const cutOutput = job.status === "succeeded" && job.operation === "ffmpeg_execution"
            && job.result_url === cutUrl && output.base_version_id === job.base_version_id
            && output.output_refs.length === 1 && output.output_urls?.length === 1
            && output.output_urls[0] === `${cutUrl}/outputs/1`;
        return <>
          <p role="status">已读取 {output.output_refs.length} 个媒体产物。</p>
          {cutOutput ? <CutOutput key={job.job_id} taskId={taskId} jobId={job.job_id} /> : null}
        </>;
    }
    return null;
}
function RecoveredGraphicSource({ taskId, source, graphicEditor, restored = true, applied, restore, createdAt }: {
    taskId: string;
    source: TaskMediaResultMap["graphic_source"];
    graphicEditor: ReactNode;
    restored?: boolean;
    applied?: boolean;
    restore?: ReactNode;
    createdAt?: string;
}) {
    const [preparing, setPreparing] = useState(false);
    return <section aria-label={restored ? "恢复的图片来源" : undefined}>
      <GraphicSourcePreview taskId={taskId} source={source} name={source.name} defer={!restored}>{ready => <>
        {restored ? <span role="status">{applied ? "已应用到当前时间线" : "预览已恢复 · 未应用到当前时间线"}</span> : null}
        {restore}
        {graphicEditor ? <Button variant="outline" type="button" disabled={!ready} onClick={() => setPreparing(true)}>准备图片图层</Button> : null}
        {createdAt ? <time className={styles.runEstimate} dateTime={createdAt}>{new Date(createdAt).toLocaleString("zh-CN")}</time> : null}
      </>}</GraphicSourcePreview>
      {preparing && restored ? graphicEditor : null}
    </section>;
}
