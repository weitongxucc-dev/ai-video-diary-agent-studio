"use client";
import { WorkspaceAudio, WorkspaceVideo } from "../workbench/WorkspaceMedia";
import { useWorkspacePage } from "../workbench/context";
import type { TaskMediaJob, TaskMediaJobPage, TaskMediaResultMap } from "@/lib/types";
import NextImage from "next/image";
import { creationTaskFailureReason, creationTaskRepairAction } from "@/lib/creation-task-status";
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode, type MouseEvent, type RefObject } from "react";
import { HomeCardDialog } from "@/components/HomeCardDialog";
import { apiUrl, ApiRequestError, CreationPlanApiError, getAssistantConversation, listCreationTaskMediaJobs, taskMediaJobMatchesContext, cancelCreationTaskMediaJob, taskMediaJobLabel, getTaskJobProgress } from "@/lib/api";
import type { CreationTask, JobProgress, TaskJobProgress } from "@/lib/types";
import styles from "../CreationTaskWorkspace.module.css";
import { errorDetails } from './request-errors';
import { formatDuration, jobStatusLabel, jobKindLabel } from './execution-labels';
import { originalProductionJob, originalProductionJobForDiagnostics, type OriginalProductionJob } from './assistant-result-location';
import { Button } from '../ui/button';
import { Activity } from 'lucide-react';
import { createPortal } from 'react-dom';
import { useActiveEditorDock } from '../workbench/EditorDock';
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
                    if (value.task_id!==taskId) throw new Error('工作产物回执不属于当前作品');
                    setPage(value);setError(null);
                }
            } catch(cause) {if (!controller.signal.aborted) setError(cause instanceof Error?cause.message:'工作产物状态读取失败');}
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
        }).catch(cause=>{if (!controller.signal.aborted) setPreviewError(cause instanceof Error?cause.message:'预览读取失败');});
        return ()=>{controller.abort();if (objectUrl) URL.revokeObjectURL(objectUrl);};
    },[taskId,selected,viewActive]);
    const current=page?.task_id===taskId?page:null;
    if (!error && (!current || current.total_count===0)) return null;
    const statuses:Record<string,string>={queued:'等待执行',waiting:'等待资源',running:'正在执行',succeeded:'执行成功',failed:'执行失败',cancel_requested:'正在停止',cancelled:'已取消',interrupted:'已中断'};
    const processStates:Record<string,string>={not_started:'未启动',running:'运行中',exited:'已退出',unknown:'待核对'};
    const releaseStates:Record<string,string>={not_acquired:'未占用',released:'已释放',unknown:'待核对'};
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
            <strong>{item.operation==='register_task_artifacts'?'产物登记':item.operation==='native_task_file'?'工作文件':'程序执行'} · {statuses[item.status]??item.status}</strong>
            <p>进程：{processStates[item.process_state]??item.process_state} · 资源：{releaseStates[item.release_state]??item.release_state}</p>
            {item.failure_reason?<p>失败原因：{item.failure_reason}</p>:null}
            {item.waiting_reason?<p>等待原因：{item.waiting_reason}</p>:null}
            {item.repair_action?<p>恢复方式：{item.repair_action}</p>:null}
            {item.artifacts.map(artifact=><div key={artifact.artifact_id}>
                <p>{artifact.role} · {artifact.media_type} · {(artifact.size_bytes/1024).toFixed(1)} KB</p>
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
          <p>{jobKindLabel(result.job.kind)} · {jobStatusLabel(result.job.status)} · 进度 {result.job.progress}%</p>
          <p className={styles.runEstimate}>{formatJobTimes(result.job)} · 更新于 <time dateTime={result.job.updated_at}>{new Date(result.job.updated_at).toLocaleString("zh-CN")}</time></p>
          {result.job.failure_reason ? <p>失败原因：{creationTaskFailureReason(result.job.failure_reason, result.job.kind)}</p> : null}
          {result.job.repair_action ? <p>下一步：{creationTaskRepairAction(result.job.repair_action)}</p> : null}
          {result.job.status === "succeeded" && result.proof.outputNotChecked ? <p>本次成片已生成，原对话尚无完整的助手抽查结论。</p> : null}
          <details><summary>作业与版本标识</summary><p style={{overflowWrap:"anywhere"}}>原作业：{result.job.id}</p>
            {result.proof.versionId ? <p style={{overflowWrap:"anywhere"}}>原交付版本：{result.proof.versionId}</p> : null}
          </details>
        </>}
      <Button variant="ghost" type="button" disabled={!result} onClick={() => setRetry(value => value + 1)}>重读作业记录</Button>
    </section>;
}

/**
 * 作业进度读后台已经落库的作业行：重开应用读到同一批记录，页面关闭不改变它们。
 * 作业还在排队或执行时按固定间隔重新读取，结束后停止；切换任务时丢弃旧结果。
 * 读不到就明说并给出重试，不静默当成没有作业。
 */
export function JobProgressPanel({ graphicEditor, task, taskId, refreshToken, pendingEditJobId, onEditSettled, showLiveStatus, mediaJob, onCancelMedia, selectedRefs, appliedGraphicRefs = [], restoreBusy, onRestoreMedia, restoredProposal, onCloseRestoredProposal, recoveredMedia, originalJob, onCloseOriginalJob, detailsAnchor }: {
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
    function restore(item: TaskMediaJob, event: MouseEvent<HTMLButtonElement>) {
        if (item.result_kind !== "edit_preview") {
            onRestoreMedia(item);
            return;
        }
        recoveryRead.current?.abort();
        const controller = new AbortController();
        recoveryRead.current = controller;
        recoveryPosition.current = { button: event.currentTarget, scrollTop: detailsContent.current?.parentElement?.scrollTop ?? 0 };
        onRestoreMedia(item, controller.signal);
    }
    useLayoutEffect(() => {
        if (!viewActive || !detailsOpen || originalJob) return;
        return () => recoveryRead.current?.abort();
    }, [viewActive, detailsOpen, originalJob]);
    useLayoutEffect(() => {
        if (!viewActive || !detailsOpen || originalJob) return;
        const scrollBody = detailsContent.current?.parentElement;
        if (showsProposal && !proposalWasVisible.current) {
            if (scrollBody) scrollBody.scrollTop = 0;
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
    }, [viewActive, detailsOpen, originalJob, showsProposal, restoreBusy]);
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
        }).catch(cause => {
            if (!controller.signal.aborted) {
                setMediaReadError(errorDetails(cause).message);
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
            catch (cause) {
                if (!active)
                    return;
                setReadError(errorDetails(cause).message);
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
        catch (cause) {
            setReadError(errorDetails(cause).message);
        }
    }
    const recoveryCandidates = mediaPage?.items.filter(item => taskMediaJobMatchesContext(item, task.current_timeline_version_id, selectedRefs)) ?? [];
    const recoveredInList = !mediaLoading && !mediaReadError && recoveredMedia?.job.result_kind === "graphic_source"
      && recoveryCandidates.some(item => item.job_id === recoveredMedia.job.job_id && item.status === "succeeded" && item.result);
    const current = progress?.current ?? null;
    const history = progress?.items.filter(item => item.id !== current?.id) ?? [];
    const live = current?.status === "running" || current?.status === "queued";
    return <section aria-label="作业进度" className={styles.jobProgress}>
    {mediaJob && mediaJob.status !== "succeeded" ? <span role="status">{taskMediaJobLabel(mediaJob)}{["queued", "running", "interrupted"].includes(mediaJob.status) ? <button type="button" onClick={onCancelMedia}>取消预览</button> : null}</span> : null}
    {showLiveStatus && live ? <span>{jobKindLabel(current.kind)} · {jobStatusLabel(current.status)} · 进度 {current.progress}%</span> : showLiveStatus && (current?.status === "failed" || current?.status === "interrupted") ? <span>后台有步骤需要处理</span> : null}
    {readError ? <span role="status">后台记录更新未完成</span> : null}
    {toolsHost && viewActive ? createPortal(<Button variant="ghost" aria-label="运行详情" title="查看后台作业、预览与原请求" aria-haspopup="dialog" aria-expanded={detailsOpen && !originalJob} onClick={openDetails}><Activity size={14} aria-hidden /><span>运行详情</span></Button>, toolsHost) : <button type="button" aria-haspopup="dialog" aria-expanded={detailsOpen && !originalJob} onClick={openDetails}>运行详情</button>}
    <HomeCardDialog kind="detail" title={showsProposal ? "修改提案" : "运行详情"} anchor={anchor} open={detailsOpen || Boolean(originalJob)} onClose={closeDetails}>
      {originalJob ? <OriginalJobDetails target={originalJob}/> : <>
      <div ref={detailsContent} hidden={showsProposal}>
      <MediaVisibilityContext.Provider value={viewActive && detailsOpen && !showsProposal}>
      {readError ? <p role="alert" className={styles.jobRefreshError}>最新一次刷新失败：{readError} <button onClick={() => setRetryTick(value => value + 1)} type="button">重试</button></p> : null}
      <section aria-label="可恢复的媒体预览">
        <h3 ref={recoveryHeading} tabIndex={-1}>恢复媒体预览</h3>
        {mediaLoading ? <p role="status">正在读取预览记录…</p> : null}
        {mediaReadError ? <div role="alert"><span>预览记录未读取：{mediaReadError}</span><button type="button" onClick={() => setMediaRetry(value => value + 1)}>重读预览记录</button></div> : null}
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
        {mediaJob ? <p>{taskMediaJobLabel(mediaJob)}{mediaJob.repair_action ? ` · ${mediaJob.repair_action}` : ""}</p> : null}
        {current ? <p>{jobKindLabel(current.kind)} · {jobStatusLabel(current.status)} · 进度 {current.progress}%</p> :
          <p>{!progress ? "正在读取后台记录…" : progress.items.length ? "当前没有可追踪的后台作业。" : "这个任务还没有后台作业记录。"}</p>}
        {current ? <p className={styles.runEstimate}>{formatJobTimes(current)} · 更新于 <time dateTime={current.updated_at}>{new Date(current.updated_at).toLocaleString("zh-CN")}</time></p> : null}
        {live ? <p className={styles.runEstimate}>预计等待：{formatDuration(current.wait_estimate_seconds)} · 预计处理：{formatDuration(current.processing_estimate_seconds)}{current.estimate_basis ? `（依据：${current.estimate_basis}）` : current.wait_estimate_seconds === null && current.processing_estimate_seconds === null ? "（尚无可信样本，无法预计）" : ""}</p> : null}
        {live && current.kind === "creation_task_media" && current.id !== mediaJob?.job_id ? <div className={styles.runActions}><button type="button" onClick={() => void cancelCurrentMedia()}>取消媒体处理</button></div> : null}
        {current && (current.status === "failed" || current.status === "interrupted" || current.status === "cancelled" && Boolean(current.failure_reason || current.repair_action)) ? <div role="alert" className={styles.jobFailure} aria-label="当前作业失败信息"><strong>{current.status === "failed" ? "当前作业失败" : current.status === "interrupted" ? "当前作业已中断" : "当前作业未完成"}</strong>{current.failure_reason ? <p>失败原因：{creationTaskFailureReason(current.failure_reason, current.kind)}{current.impact ? ` · ${current.impact}` : ""}</p> : null}{current.repair_action ? <p>下一步：{creationTaskRepairAction(current.repair_action)}</p> : null}{current.failure_reason ? <details><summary>后台原始记录</summary><p>{current.failure_reason}</p></details> : null}</div> : null}
      </section>
      {history.length > 0 ? <details><summary>查看历史作业（{history.length} 条）</summary><ol>{history.map(item => <li key={item.id}>{jobKindLabel(item.kind)} · {item.missing_device_request ? "未找到设备请求" : jobStatusLabel(item.status)} · 进度 {item.progress}% · {formatJobTimes(item)} · 更新于 {new Date(item.updated_at).toLocaleString("zh-CN")}{item.failure_reason ? ` · 失败原因：${item.failure_reason}${item.repair_action ? ` · 下一步：${item.repair_action}` : ""}` : ""}</li>)}</ol></details> : null}
      <details className={styles.traceDetails}><summary>任务版本与时间</summary><p>版本 {task.timeline_sequence}</p><p>最近更新：<time dateTime={task.updated_at}>{new Date(task.updated_at).toLocaleString("zh-CN")}</time></p><p>恢复记录：{task.recovery_point}</p></details>
      </MediaVisibilityContext.Provider>
      </div>
      {showsProposal ? <div ref={proposalContent} tabIndex={-1} aria-label="修改提案">{restoredProposal}</div> : null}
      </>}
    </HomeCardDialog>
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
          <p role="status">媒体输出已登记：{output.output_refs.length} 个产物；时间线版本 {output.timeline_version_id}。</p>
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
