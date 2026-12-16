"use client";
import { WorkspaceVideo, WorkspaceAudio } from "../workbench/WorkspaceMedia";
import { LoaderCircle, UserRound } from "lucide-react";
import { deviceWaitMessage } from "@/lib/creation-task-status";
import { apiUrl } from "@/lib/api";
import type { CreationTaskPersonRender, CreationTaskWorkspace as WorkspaceState } from "@/lib/types";
import styles from "../CreationTaskWorkspace.module.css";
import { narrationSegmentStatus, segmentRevisionStatus, segmentAdoptionReason } from './stage-labels';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Button } from '../ui/button';
import { ApiRequestError } from "@/lib/api/transport";
import { adoptNarrationDuration, readNarrationDuration, type NarrationDurationStatus, type NarrationDurationRequest } from "@/lib/api/narration-duration";
import { visibleError } from "../material-library/material-errors";
import { readCreationTaskSegments, readCreationTaskBudget, readCreationTaskSegmentRevision, resumeCreationTaskSegmentRevision } from '@/lib/api/task-media';
import type { CreationTaskSegments, CreationTaskSegment, CreationTaskBudget, CreationTaskSegmentRevision } from '@/lib/types/creation-tasks';

export function NarrationDurationReviewPanel({ taskId, onSaved }: { taskId: string; onSaved?: () => void }) {
  const [status, setStatus] = useState<NarrationDurationStatus>();
  const [error, setError] = useState("");
  const [readError, setReadError] = useState("");
  const [saved, setSaved] = useState<number | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [uncertain, setUncertain] = useState(false);
  const pending = useRef<NarrationDurationRequest | null>(null);
  const saving = useRef(false);
  const readVersion = useRef(0);

  useEffect(() => {
    let active = true;
    let reading = false;
    async function refresh() {
      if (reading || saving.current) return;
      reading = true;
      const version = readVersion.current;
      try {
        const result = await readNarrationDuration(taskId);
        if (!active || version !== readVersion.current) return;
        if (result.task_id !== taskId) throw new Error("配音进度返回的作品不匹配。");
        setStatus(result);
        setReadError("");
      } catch (cause) {
        if (active && version === readVersion.current && !pending.current) {
          setReadError(visibleError(cause, "无法读取配音进度。"));
        }
      } finally {
        reading = false;
      }
    }
    void refresh();
    const timer = setInterval(() => void refresh(), 5000);
    return () => { active = false; clearInterval(timer); };
  }, [taskId]);

  async function adopt() {
    if (saving.current || (!status?.review_id && !pending.current)) return;
    if (!pending.current && status?.review_id) {
      pending.current = { request_id: crypto.randomUUID(), review_id: status.review_id };
    }
    const input = pending.current;
    if (!input) return;
    saving.current = true;
    readVersion.current += 1;
    setReadError("");
    setSubmitting(true);
    setError("");
    try {
      const receipt = await adoptNarrationDuration(taskId, input);
      pending.current = null;
      setUncertain(false);
      setSaved(receipt.duration_target_seconds);
      setStatus(current => current && { ...current, target_seconds: receipt.duration_target_seconds, review_id: null });
      onSaved?.();
    } catch (cause) {
      const rejected = cause instanceof ApiRequestError && cause.status < 500;
      if (rejected) pending.current = null;
      setUncertain(!rejected);
      setError(visibleError(cause, rejected ? "无法采用此时长，请刷新后核对。" : "保存结果待确认，请查询原请求。"));
    } finally {
      saving.current = false;
      setSubmitting(false);
    }
  }

  if (!status && !readError && !error && !uncertain && saved === null) return null;
  return <section className={styles.workSection} aria-label="配音进度与交付时长">
    {status && <p role="status">正式配音已完成 {status.completed_sections} / {status.total_sections} 段 ·
      实测 {status.measured_seconds.toFixed(2)} 秒 · 目标 {status.target_seconds.toFixed(2)} 秒</p>}
    {status?.review_id && !uncertain && <p>完整配音已保存。将交付时长调整为 {status.minimum_delivery_seconds.toFixed(2)} 秒后，可以继续使用这些配音。</p>}
    {readError && <p role="status">{readError}</p>}
    {error && <p role="alert">{error}</p>}
    {saved !== null && <p role="status">已保存 {saved.toFixed(2)} 秒的交付时长。点击继续制作即可合并已有配音。</p>}
    {(status?.review_id || uncertain) && <Button type="button" onClick={() => void adopt()} disabled={submitting}>
      {submitting ? "正在保存" : uncertain ? "查询原保存结果" : "采用完整配音时长"}
    </Button>}
  </section>;
}

type SectionCandidateReceipt =
    | { status: 'applied'; requestId: string; operationId: string; resultVersionId: string }
    | { status: 'canceled' | 'proposed' }
    | { status: 'rejected' | 'unknown'; error: string };

type SectionCandidateAction = (taskId: string, proposalId: string) => Promise<SectionCandidateReceipt>;
type WindowWithSectionCandidate = Window & { electronAPI?: {
    confirmSectionCandidate?: SectionCandidateAction;
    querySectionCandidateConfirmation?: SectionCandidateAction;
} };

function SegmentWait({ reason }: { reason: string | null }) {
    const message = deviceWaitMessage(reason);
    return message ? <p>{message}</p> : null;
}

export function SegmentProductionPanel({ taskId, onAdopted }: { taskId: string; onAdopted?: () => Promise<void> }) {
    const [segments,setSegments]=useState<CreationTaskSegments|null>(null);
    const [budget,setBudget]=useState<CreationTaskBudget|null>(null);
    const [preview,setPreview]=useState<CreationTaskSegment|null>(null);
    const [error,setError]=useState<string|null>(null);
    const [segmentReadError,setSegmentReadError]=useState(false);
    const [budgetError,setBudgetError]=useState<string|null>(null);
    const [reading,setReading]=useState(false);
    const [revision,setRevision]=useState(0);
    const [offset,setOffset]=useState(0);
    const [receipt,setReceipt]=useState<CreationTaskSegmentRevision|null>(null);
    const detailsPanel=useRef<HTMLDivElement>(null);
    const detailTrigger=useRef<HTMLButtonElement|null>(null);
    const [readingReceipt,setReadingReceipt]=useState(false);
    const [receiptUnknown,setReceiptUnknown]=useState(false);
    useEffect(() => {
        if (readingReceipt) return;
        const trigger=detailTrigger.current;
        detailTrigger.current=null;
        if (trigger && trigger === document.activeElement && receipt?.task_id === taskId && !receiptUnknown)
            detailsPanel.current?.focus();
    }, [readingReceipt, receipt, receiptUnknown, taskId]);
    const [adoption,setAdoption]=useState<{ taskId: string; proposalId: string; result: SectionCandidateReceipt }>();
    const [adopting,setAdopting]=useState(false);
    const adoptionInFlight=useRef(false);
    const receiptScope=useRef({taskId,sequence:0});
    if (receiptScope.current.taskId!==taskId) receiptScope.current={taskId,sequence:0};
    useEffect(()=>{const scope=receiptScope.current;setReadingReceipt(false);setReceiptUnknown(false);
        adoptionInFlight.current=false;setAdopting(false);
        return()=>{scope.sequence++;};},[taskId]);
    async function inspectReceipt(requestId:string, recover=false) {
        const scope=receiptScope.current,sequence=++scope.sequence;
        const owns=()=>receiptScope.current===scope && scope.sequence===sequence;
        if (receipt?.request_id !== requestId) setReceipt(null);
        setReadingReceipt(true);
        try {
            let value=await readCreationTaskSegmentRevision(taskId,requestId);
            if (value.task_id!==taskId || value.request_id!==requestId) throw new Error('修改回执身份不一致');
            if (!owns()) return;
            if (recover && value.recovery?.action==='resume_original') {
                const originalJob=value.job_id;
                value=await resumeCreationTaskSegmentRevision(taskId,requestId);
                if (value.task_id!==taskId || value.request_id!==requestId || value.job_id!==originalJob)
                    throw new Error('恢复回执未保留原请求和作业，请先查询原结果');
            }
            if (owns()) {setReceipt(value);setReceiptUnknown(false);setError(null);refresh();}
        } catch {
            if (owns()) {
                setReceiptUnknown(true);
                setError(receipt?.request_id === requestId ? null : "暂时无法查看这次修改，请重新打开修改详情。");
            }
        }
        finally {if (owns()) setReadingReceipt(false);}
    }
    const proposalId=!receiptUnknown && receipt?.task_id===taskId && receipt.status==='succeeded' && receipt.adoption?.status==='candidate'
        && typeof receipt.result?.adoption_proposal_id==='string' && receipt.result.adoption_proposal_id
        ? receipt.result.adoption_proposal_id : null;
    const bridge=typeof window==='undefined'?undefined:(window as WindowWithSectionCandidate).electronAPI;
    const adoptionResult=adoption?.taskId===taskId && adoption.proposalId===receipt?.result?.adoption_proposal_id
        ? adoption.result : undefined;
    async function adoptCandidate(queryOnly: boolean) {
        const action=queryOnly?bridge?.querySectionCandidateConfirmation:bridge?.confirmSectionCandidate;
        if (!proposalId || !receipt || !action || readingReceipt || adoptionInFlight.current) return;
        const scope=receiptScope.current,sequence=scope.sequence,requestId=receipt.request_id;
        const owns=()=>receiptScope.current===scope && scope.sequence===sequence;
        const originalUnknown={status:'unknown',error:'原确认结果尚未核实，请查询原确认结果。'} as const;
        adoptionInFlight.current=true;
        setAdopting(true);
        try {
            let result: SectionCandidateReceipt;
            try {
                result=await action(taskId,proposalId);
            } catch {
                result=originalUnknown;
            }
            if (!owns()) return;
            if (queryOnly && result.status==='rejected') result={status:'unknown',error:result.error};
            setAdoption({taskId,proposalId,result});
            if (result.status==='applied') {
                void inspectReceipt(requestId);
                await onAdopted?.().catch(()=>{
                    if (receiptScope.current===scope) setError('采用已保存，暂未刷新作品，请重新打开当前作品核对。');
                });
            }
        } finally {
            if (receiptScope.current===scope) {
                adoptionInFlight.current=false;
                setAdopting(false);
            }
        }
    }
    const refresh=useCallback(()=>setRevision(value=>value+1),[]);
    useEffect(()=>{
        let active=true,readingNow=false;
        async function read() {
            if (readingNow) return;
            readingNow=true; setReading(true);
            const [media,usage]=await Promise.allSettled([readCreationTaskSegments(taskId,offset),readCreationTaskBudget(taskId)]);
            if (!active) return;
            const validSegments = media.status === 'fulfilled' && media.value.task_id === taskId;
            setSegmentReadError(!validSegments);
            if (validSegments) setSegments(media.value);
            if (usage.status==='fulfilled' && usage.value.task_id===taskId) {setBudget(usage.value);setBudgetError(null);}
            else {setBudget(null);setBudgetError('暂时无法查看用量和费用，请刷新状态。');}
            readingNow=false;setReading(false);
        }
        void read();
        const timer=setInterval(()=>void read(),5000);
        return ()=>{active=false;clearInterval(timer);};
    },[taskId,revision,offset]);
    const selected=preview?.task_id===taskId?preview:null;
    const current=segments?.task_id===taskId?segments:null;
    const currentSelected=current?.segments.find(item=>item.section_id===selected?.section_id);
    const newer=Boolean(selected && currentSelected?.video && currentSelected.segment_version!==selected.segment_version);
    const usage=budget?.task_id===taskId?budget:null;
    const paid=usage?.actual_cost;
    const actualKnown=paid?.amount!==null && paid?.amount!==undefined && paid.supplier_usage_refs.length>0 && paid.pricing_or_invoice_refs.length>0;
    const statuses:Record<string,string>={queued:'等待执行',running:'正在制作',succeeded:'制作完成',failed:'制作失败',cancelled:'已取消',interrupted:'已中断',blocked:'等待恢复'};
    return <section className={styles.workSection} aria-label="分段预览与修改">
        <div className={styles.sectionHeading}><div><h2>分段预览</h2><p>{current?`${current.available_video_count} / ${current.segments.length} 段有声视频可播放${current.total_count>current.segments.length?`（本页，共 ${current.total_count} 段）`:""}`:segmentReadError?'暂时无法查看分段':'正在读取分段'}</p></div><Button variant="outline" onClick={refresh} disabled={reading}>刷新状态</Button></div>
        {error?<p role="alert">{error}</p>:null}
        {segmentReadError ? <p role="alert">分段信息未更新，请刷新状态。</p> : null}
        {selected?.video?<div className={styles.segmentVideoPreview}>
            <WorkspaceVideo key={selected.video.url} controls preload="metadata" src={apiUrl(selected.video.url)} aria-label={`第 ${selected.ordinal} 段有声预览`}/>
            <p>第 {selected.ordinal} 段 · {selected.video.duration_seconds.toFixed(1)} 秒 · {currentSelected?.adopted && currentSelected.segment_version===selected.segment_version?'当前采用的段版本':'历史或候选段版本'}</p>
            {newer && currentSelected?<div role="status"><p>本段已有新版本，当前预览保持原版本。</p><Button variant="outline" onClick={()=>setPreview(currentSelected)}>查看新版本</Button></div>:null}
        </div>:null}
        <div className={styles.segmentProductionList}>
            {current?.segments.map(segment=><article key={segment.section_id}>
                <div><strong>第 {segment.ordinal} 段 · {segment.title}</strong><span>{segment.video?(segment.adopted?'段视频已采用':'历史或候选段视频'):segment.audio?.status==='failed'?'配音失败':segment.audio?.status==='generating'?'正在配音':'等待生成片段'}</span></div>
                <p>{segment.text}</p>
                {segment.video?<Button variant="outline" aria-pressed={selected?.section_id===segment.section_id && selected.segment_version===segment.segment_version} onClick={()=>setPreview(segment)}>播放本段</Button>:null}
                {!segment.video && segment.historical_video?<Button variant="outline" onClick={()=>setPreview({...segment,video:segment.historical_video!})}>查看历史段视频</Button>:null}
                {current.revision_requests.items.filter(request=>request.section_id===segment.section_id).map((request, index)=><div className={styles.segmentRevisionReceipt} key={request.request_id}>
                    <strong>本段修改 {index + 1} · {Object.hasOwn(statuses, request.status) ? statuses[request.status] : '状态待核对'}</strong>
                    <SegmentWait reason={request.waiting_reason}/>
                    <Button variant="outline" aria-disabled={readingReceipt || adopting} onClick={event=>{
                        if (readingReceipt || adopting) return;
                        detailTrigger.current=event.currentTarget;
                        void inspectReceipt(request.request_id);
                    }}>查看修改详情</Button>
                </div>)}
            </article>)}
        </div>
        {current && (current.offset>0 || current.truncated)?<div><Button variant="outline" disabled={reading || offset===0} onClick={()=>setOffset(Math.max(0,offset-30))}>上一页</Button><Button variant="outline" disabled={reading || !current.truncated} onClick={()=>setOffset(offset+30)}>下一页</Button></div>:null}
        {current?.revision_requests.truncated?<p>当前显示 {current.revision_requests.items.length} / {current.revision_requests.total_count} 条修改记录。</p>:null}
        {receipt?.task_id===taskId?<div ref={detailsPanel} tabIndex={-1} role="region" className={styles.segmentRevisionReceipt} aria-label="修改详情"><strong>{segmentRevisionStatus(receipt)}</strong>
            <p>内容检查：{receipt.rules_check.status==='passed'?'通过':receipt.rules_check.status==='failed'?'未通过':'待核对'}{receipt.semantic_review_ref ? ' · 已记录修改前后的对照' : ''}</p>
            <SegmentWait reason={receipt.waiting_reason}/>
            {receipt.adoption?.reason?<p>{segmentAdoptionReason(receipt.adoption.reason)}</p>:null}
            {receiptUnknown?<p role="status">暂时无法确认修改结果，请查询原修改结果。</p>:null}
            <Button variant="outline" aria-disabled={readingReceipt || adopting} onClick={()=>{if (!readingReceipt && !adopting) void inspectReceipt(receipt.request_id);}}>查询原修改结果</Button>
            {receipt.recovery?.action==='resume_original' && !receiptUnknown?<Button variant="outline" disabled={readingReceipt || adopting} onClick={()=>void inspectReceipt(receipt.request_id,true)}>恢复原段修改</Button>:null}
            {proposalId && adoptionResult?.status!=='applied' ? bridge?.confirmSectionCandidate && bridge.querySectionCandidateConfirmation
                ? <Button type="button" disabled={readingReceipt} aria-disabled={adopting}
                    onClick={()=>void adoptCandidate(adoptionResult?.status==='unknown')}>
                    {adoptionResult?.status==='unknown'?'查询原确认结果':adoptionResult?.status==='proposed'?'重新确认同一候选':'采用此候选'}
                </Button>
                : <p>请在曜核桌面应用中确认采用此候选。</p> : null}
            <p role="status">{adoptionResult?.status==='applied' && receipt.adoption?.status==='candidate'
                ? readingReceipt?'已采用，正在核对修改结果。':'采用已保存，可查询原修改结果。'
                : adoptionResult?.status==='proposed' ? '尚未采用，可重新确认同一候选。'
                : adoptionResult?.status==='unknown' ? '暂时无法确认是否已采用，请查询原确认结果。'
                : adoptionResult?.status==='rejected' ? '未能采用此候选，请先核对原修改结果。' : ''}</p>
        </div>:null}
        <details className={styles.segmentUsage}><summary>费用与资源记录</summary>
            {budgetError ? <p role="status">{budgetError}</p> : usage ? <>
                <p>{usage.authorization_coverage === 'tts_pcm_only' ? '额度只计算配音和音频处理，不含视频制作等其他步骤。' : '这部作品还没有配音额度记录。'}</p>
                {usage.status === 'authorization_scope_mixed' ? <p role="status">各项配音额度状态不同，请逐项查看。其他额度可用时，本次制作仍需核对原额度。</p> : null}
                {usage.scopes.map((scope, index) => <section key={scope.authorization.scope_id} aria-label={`配音额度 ${index + 1}`}>
                    <h3>配音额度 {index + 1}</h3>
                    <p>状态：{{available:'额度可用',revoked:'授权已撤销',usage_unknown:'用量待核对，仍保留预留额度',exhausted:'累计额度已用尽'}[scope.status]}</p>
                    <p>累计上限：执行 {scope.authorization.limits.execution_seconds === null ? '未设置' : `${scope.authorization.limits.execution_seconds.toLocaleString()} 秒`} · 生成 {scope.authorization.limits.generated_bytes === null ? '未设置' : `${scope.authorization.limits.generated_bytes.toLocaleString()} 字节`}</p>
                    <p>本范围已结算：执行 {scope.usage.execution_seconds.toLocaleString()} 秒 · 生成 {scope.usage.generated_bytes.toLocaleString()} 字节</p>
                    <p>本范围预留：执行 {scope.usage.reserved_seconds.toLocaleString()} 秒 · 生成 {scope.usage.reserved_bytes.toLocaleString()} 字节</p>
                    <p>剩余额度：{scope.status === 'usage_unknown' ? '用量核对后可查看' : `执行 ${scope.remaining.execution_seconds === null ? '未提供数值（未设置累计上限）' : `${scope.remaining.execution_seconds.toLocaleString()} 秒`} · 生成 ${scope.remaining.generated_bytes === null ? '未提供数值（未设置累计上限）' : `${scope.remaining.generated_bytes.toLocaleString()} 字节`}`}</p>
                    {scope.usage.unknown_unit_count > 0 ? <p>还有 {scope.usage.unknown_unit_count} 项用量未确认。</p> : null}
                    <details>
                        <summary>授权来源与目标</summary>
                        <p>来源：{scope.authorization.policy_kind === 'local_goal' ? '本机制作授权' : '指定总额度的授权'}</p>
                        <p>适用范围：{scope.authorization.target_task_ids.includes(taskId)
                            ? scope.authorization.target_task_ids.length === 1 ? '仅当前作品' : `含当前作品，共 ${scope.authorization.target_task_ids.length} 部作品`
                            : '暂时无法确定，请刷新状态。'}</p>
                    </details>
                </section>)}
            <p>实际费用：{actualKnown?`${paid!.amount} ${paid!.currency??''}`:'待核对供应商用量或账单'}</p>
            <p>费用估算：{typeof usage?.estimates.cost==='number'?usage.estimates.cost:'暂无估算'} · 完成时间估算：{typeof usage?.estimates.eta_seconds==='number'?`${usage.estimates.eta_seconds} 秒`:'暂无估算'}</p>
            <p>已记录执行 {usage.resources.settled_execution_seconds.toFixed(1)} 秒 · 生成 {(usage.resources.settled_generated_bytes/1048576).toFixed(1)} MB</p><p>{usage.resources.coverage==='complete'?'这里只统计已记录的步骤，不含整部作品的全部用量。':'用量记录尚待核对，当前数字为已记录部分'}</p>{usage.status==='unit_budget_blocked'?<p role="status">这一步需要的资源超过单次限额，请核对本次制作的额度。</p>:null}
            </> : <p>正在读取用量和费用…</p>}
        </details>
    </section>;
}
export function PersonRenderPanel({ busy, onGenerate, selectedRender, selectedSegmentId, hasPerson }: {
    busy: boolean;
    onGenerate: (segmentId: string) => void;
    selectedRender: CreationTaskPersonRender | null;
    selectedSegmentId: string | null;
    hasPerson: boolean;
}) {
    return (<div className={styles.personRenderPanel}>
      <div>
        <UserRound size={18}/>
        <div><strong>人物口型预览</strong><p>选择一段配音，用当前人物版本检查口型效果；确认编辑后才会进入成片时间线。</p></div>
      </div>
      {!hasPerson ? <span role="status">当前方案没有选择人物版本；请先在制作方案中选择人物。</span> : null}
      {!selectedSegmentId ? <span>先选择上方一段配音</span> : null}
      {selectedSegmentId && !selectedRender && hasPerson ? <button className="modern-primary-button" disabled={busy} onClick={() => onGenerate(selectedSegmentId)} type="button">生成人物口型预览</button> : null}
      {selectedRender?.status === "running" || selectedRender?.status === "pending" ? <span><LoaderCircle className="is-spinning" size={15}/>正在生成人物口型预览</span> : null}
      {selectedRender?.status === "failed" ? <div className={styles.personRenderFailure}><strong>生成没有完成</strong><p>{selectedRender.impact ?? selectedRender.failure_reason}</p>{selectedRender.repair_action ? <small>{selectedRender.repair_action}</small> : null}<button className="modern-primary-button" disabled={busy} onClick={() => onGenerate(selectedSegmentId!)} type="button">重新生成</button></div> : null}
      {selectedRender?.status === "ready" && selectedRender.media_url ? <div className={styles.personRenderPreview}><WorkspaceVideo controls preload="metadata" src={apiUrl(selectedRender.media_url)}/><p>{selectedRender.model_id} · {selectedRender.duration_seconds?.toFixed(1)} 秒 · 人物 {selectedRender.person_version}</p></div> : null}
    </div>);
}
export function NarrationResultView({ busy, onGeneratePersonRender, onSelect, selectedSegmentId, hasPerson, taskId, narration, personRenders }: {
    busy: boolean;
    onGeneratePersonRender: (segmentId: string) => void;
    taskId: string;
    narration: WorkspaceState["narration"];
    personRenders: WorkspaceState["person_renders"];
    onSelect: (segmentId: string) => void;
    selectedSegmentId: string | null;
    hasPerson: boolean;
}) {
    if (!narration)
        return null;
    const ready = narration.segments.length > 0 && narration.segments.every(segment => segment.status === "ready");
    const selectedRender = personRenders.find((render) => render.narration_segment_id === selectedSegmentId) ?? null;
    return (<section className={styles.workSection}>
      <div className={styles.sectionHeading}><div><h2>试听当前声音来源</h2><p>{narration.model_id ?? "本机录音"} · {narration.duration_seconds.toFixed(1)} 秒{narration.sample_rate ? ` · ${narration.sample_rate} Hz` : ""}</p></div><span className={styles.artifactStatus}>{ready ? "已采用" : narration.segments.some(segment => segment.status === "failed") ? "有段落未完成" : "等待配音完成"}</span></div>
      {ready ? <WorkspaceAudio className={styles.audioPreview} controls preload="metadata" src={apiUrl(`/api/creation-tasks/${taskId}/narration/audio`)}/> : null}
      <div className={styles.narrationSegments}>
        {narration.segments.map((segment, index) => (<article className={selectedSegmentId === segment.id ? styles.selectedSegment : ""} key={segment.id}>
            <button aria-label={`选择配音 ${index + 1}`} aria-pressed={selectedSegmentId === segment.id} disabled={busy} onClick={() => onSelect(segment.id)} type="button">
              <span>第 {index + 1} 段</span>
              <strong>{segment.text}</strong>
              <small>{segment.duration_seconds !== null ? `${segment.duration_seconds.toFixed(1)} 秒 · ` : ""}{narrationSegmentStatus(segment.status)}</small>
            </button>
            {segment.audio_url ? <WorkspaceAudio aria-label={`试听配音 ${index + 1}`} controls preload="metadata" src={apiUrl(segment.audio_url)}/> : null}
          </article>))}
      </div>
      <PersonRenderPanel busy={busy} onGenerate={onGeneratePersonRender} selectedRender={selectedRender} selectedSegmentId={selectedSegmentId} hasPerson={hasPerson}/>
    </section>);
}
