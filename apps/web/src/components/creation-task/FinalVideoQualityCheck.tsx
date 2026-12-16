"use client";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { checkCreationTaskQuality, getCreationTaskQualityCheck, CreationPlanApiError } from "@/lib/api";
import { continueCreationTaskQuality } from "@/lib/api/creation-tasks";
import type { CreationTaskQualityCheck } from "@/lib/types";
import { isLocalAuthMode } from "@/lib/auth/routing";
import { subscribeLocalMemberTokenChanges } from "@/lib/local-member-auth";
import { sameDraftScope } from "@/lib/preflight-draft";
import { createClient } from "@/lib/supabase/client";
import styles from "../CreationTaskWorkspace.module.css";
import { HomeCardDialog } from "../HomeCardDialog";
import { Button } from "../ui/button";
import {
    forgetQualityCheck, qualityCheckRecovery, readPendingQualityCheck, rememberQualityCheck,
    verifiedQualityCheckScope, type PendingQualityCheck, type QualityCheckRecovery,
} from "./quality-check-recovery";
const findingLabels: Record<CreationTaskQualityCheck["findings"][number]["kind"], string> = {
    black_frame: "黑帧", truncation: "尾部截断", clipping: "音频削波",
    timestamp_offset: "起点时间戳错位", delivery_duration: "交付时长偏差",
};
type Continuation = NonNullable<CreationTaskQualityCheck["continuation"]>;
type PendingContinuation = { check_id: string; job_id: string; failed_request_id: string };
type VerifiedVideoDuration = { taskId: string; versionId: string; outputUrl: string; seconds: number };
const phaseLabels: Record<string, string> = { metadata: "媒体信息", black_frames: "黑帧检查", truncation: "尾部截断检查", clipping: "音频削波检查", finalize: "结果汇总" };
const continuationReasons: Record<NonNullable<Continuation["reason_code"]>, string> = {
    actor_unavailable: "当前执行身份尚未核验", runtime_unavailable: "后台执行环境不可用",
    original_actor_required: "仅原执行身份可以续检", source_changed: "成片或时间线已变化，不能沿原阶段续检",
    policy_unavailable: "原资源策略不可用", algorithm_changed: "检查算法已变化，不能沿原阶段续检",
    request_in_flight: "原阶段仍在排队或执行", failed_request_unavailable: "原失败执行请求不可用，当前不能续检",
};
export function FinalVideoQualityCheck({ taskId, versionId, outputUrl, onLocate, compact = false, renderReview, renderInlineDetails }: {
    compact?: boolean;
    taskId: string;
    versionId: string | null;
    outputUrl: string | null;
    onLocate: (finding: CreationTaskQualityCheck["findings"][number]) => void;
    renderInlineDetails?: (renderContent: (close?: () => void) => ReactNode, summary: ReactNode) => ReactNode;
    renderReview?: (duration: VerifiedVideoDuration | null) => ReactNode;
}) {
    const [detailsOpen, setDetailsOpen] = useState(false);
    const sourceKey = JSON.stringify([taskId, versionId, outputUrl]);
    const [reading, setReading] = useState<{ sourceKey: string; result: CreationTaskQualityCheck } | null>(null);
    const result = reading?.sourceKey === sourceKey ? reading.result : null;
    const setResult = useCallback((result: CreationTaskQualityCheck) => setReading({ sourceKey, result }), [sourceKey]);
    const [error, setError] = useState<"read" | "start" | "start-old" | "start-unmatched" | "recovery" | null>(null);
    const [submitting, setSubmitting] = useState(false);
    const [continuing, setContinuing] = useState(false);
    const [pendingContinuation, setPendingContinuation] = useState<PendingContinuation | null>(null);
    const [continuedFrom, setContinuedFrom] = useState<string | null>(null);
    const [continuationNotice, setContinuationNotice] = useState<string | null>(null);
    const [continuationError, setContinuationError] = useState<string | null>(null);
    const [identityRevision, setIdentityRevision] = useState(0);
    const revision = useRef(0);
    const recoveryAccess = useRef<QualityCheckRecovery | null>(null);
    useEffect(() => {
        const changed = () => {
            revision.current += 1;
            recoveryAccess.current = null;
            setReading(null);
            setIdentityRevision(value => value + 1);
        };
        if (isLocalAuthMode()) return subscribeLocalMemberTokenChanges(changed);
        try {
            const { data } = createClient().auth.onAuthStateChange(event => {
                if (event === "SIGNED_IN" || event === "SIGNED_OUT" || event === "USER_UPDATED") changed();
            });
            return () => data.subscription.unsubscribe();
        } catch {
            // A recovery read still verifies the scope before touching storage.
        }
    }, []);
    const resolveStart = useCallback((next: CreationTaskQualityCheck, recovery: QualityCheckRecovery, pending: PendingQualityCheck) => {
        if (readPendingQualityCheck(sessionStorage, recovery)?.id !== pending.id) {
            setError("start");
            return false;
        }
        const sameOutput = next.timeline_version_id === versionId && !next.stale && next.render_ref
            && (!pending.previousRenderRef || pending.previousRenderRef === next.render_ref);
        if (!sameOutput || !next.check_id || next.check_state === "none") {
            setError("start");
            return false;
        }
        if (pending.previousCheckKnown && next.check_id === pending.previousCheckId) {
            setError("start-old");
            return false;
        }
        if (next.start_request_matches !== true) {
            setResult(next);
            setError("start-unmatched");
            return false;
        }
        if (forgetQualityCheck(sessionStorage, recovery, pending.id)) return true;
        setError("start");
        return false;
    }, [setResult, versionId]);
    const readCheck = useCallback(async (current: number, polling = false) => {
        let recovery: QualityCheckRecovery | null = null;
        if (!polling && versionId && outputUrl) {
            try {
                const scope = await verifiedQualityCheckScope();
                recovery = await qualityCheckRecovery(scope, taskId, versionId, outputUrl);
                if (current !== revision.current) return;
            } catch {
                if (current === revision.current) setError("recovery");
                return;
            }
        }
        let next: CreationTaskQualityCheck;
        try {
            next = await getCreationTaskQualityCheck(taskId);
        } catch {
            if (current === revision.current) setError(previous => previous === "start" || previous === "start-old" || previous === "start-unmatched" ? "start" : "read");
            return;
        }
        if (current !== revision.current) return;
        if (recovery) {
            let checkingStart = false;
            try {
                const scope = await verifiedQualityCheckScope();
                if (current !== revision.current) return;
                if (!sameDraftScope(scope, recovery.scope)) throw new Error("当前身份或工作区已变化");
                const pending = readPendingQualityCheck(sessionStorage, recovery);
                recoveryAccess.current = recovery;
                if (pending) {
                    checkingStart = true;
                    next = await getCreationTaskQualityCheck(taskId, pending.id);
                    if (current !== revision.current) return;
                    const receivedScope = await verifiedQualityCheckScope();
                    if (current !== revision.current) return;
                    if (!sameDraftScope(receivedScope, recovery.scope)) throw new Error("当前身份或工作区已变化");
                    if (!resolveStart(next, recovery, pending)) return;
                }
            } catch {
                if (current === revision.current) setError(checkingStart ? "start" : "recovery");
                return;
            }
        }
        setResult(next);
        setError(null);
        return next;
    }, [taskId, setResult, versionId, outputUrl, resolveStart]);
    useEffect(() => {
        const current = ++revision.current;
        recoveryAccess.current = null;
        setReading(null);
        setError(null);
        setSubmitting(false);
        setContinuing(false);
        setPendingContinuation(null);
        setContinuedFrom(null);
        setContinuationNotice(null);
        setContinuationError(null);
        void readCheck(current);
        return () => { revision.current += 1; };
    }, [readCheck, identityRevision]);
    useEffect(() => {
        if (error || submitting || continuing || result?.check_state !== "checking" || result.stale) return;
        const current = revision.current;
        const timer = window.setTimeout(() => void readCheck(current, true), 1000);
        return () => window.clearTimeout(timer);
    }, [result, readCheck, error, submitting, continuing]);
    async function check() {
        if (!result || error || submitting || pendingContinuation || continuing) return;
        const recovery = recoveryAccess.current;
        if (!recovery) return;
        const current = revision.current;
        let dispatched = false;
        setSubmitting(true);
        setError(null);
        setContinuedFrom(null);
        setContinuationNotice(null);
        setContinuationError(null);
        try {
            const scope = await verifiedQualityCheckScope();
            if (current !== revision.current) return;
            if (!sameDraftScope(scope, recovery.scope)) throw new Error("当前身份或工作区已变化");
            const attempt = rememberQualityCheck(sessionStorage, recovery, {
                previousCheckId: result.check_id,
                previousCheckKnown: Boolean(result.check_id) || result.check_state === "none",
                previousRenderRef: result.timeline_version_id === versionId && !result.stale ? result.render_ref : null,
            });
            if (!attempt) {
                setError("start");
                return;
            }
            dispatched = true;
            const next = await checkCreationTaskQuality(taskId, attempt.id);
            if (current !== revision.current) return;
            const receivedScope = await verifiedQualityCheckScope();
            if (current !== revision.current) return;
            if (!sameDraftScope(receivedScope, recovery.scope)) {
                setError("start");
                return;
            }
            // A direct response acknowledges the reserved check (including a stale
            // or unavailable output). A later GET needs explicit request matching.
            if (!next.check_id || next.check_state === "none" ||
                !forgetQualityCheck(sessionStorage, recovery, attempt.id)) {
                setError("start");
                return;
            }
            setResult(next);
        }
        catch {
            if (current === revision.current)
                setError(dispatched ? "start" : "recovery");
        }
        finally {
            if (current === revision.current)
                setSubmitting(false);
        }
    }
    async function readOriginalCheck() {
        if (continuing || submitting) return;
        const currentRevision = revision.current;
        setContinuing(true);
        setContinuationError(null);
        try {
            const next = await readCheck(currentRevision);
            if (!next || currentRevision !== revision.current) return;
            if (pendingContinuation && next.check_id === pendingContinuation.check_id &&
                (next.check_state === "checking" || next.check_state === "done" || next.continuation?.reason_code === "request_in_flight" ||
                 (next.continuation?.failed_request_id && next.continuation.failed_request_id !== pendingContinuation.failed_request_id))) {
                setContinuedFrom(pendingContinuation.failed_request_id);
                setPendingContinuation(null);
                setContinuationNotice("原检查最新状态已读回，进度以该检查记录为准。");
            }
        } finally { if (currentRevision === revision.current) setContinuing(false); }
    }
    async function continuePhase() {
        const source = current?.continuation;
        if (error || !source?.can_request || !source.failed_request_id || !current?.check_id) return;
        const currentRevision = revision.current;
        const original = { check_id: current.check_id, job_id: source.job_id, failed_request_id: source.failed_request_id };
        setContinuing(true);
        setContinuationError(null);
        setContinuationNotice(null);
        setPendingContinuation(original);
        try {
            const receipt = await continueCreationTaskQuality(taskId, { job_id: original.job_id, failed_request_id: original.failed_request_id });
            if (currentRevision !== revision.current) return;
            if (receipt.check_id !== original.check_id || receipt.job_id !== original.job_id) {
                setContinuationError("暂时无法确认是否已继续检查，请查询原检查状态。");
                return;
            }
            setPendingContinuation(null);
            setContinuedFrom(original.failed_request_id);
            setContinuationNotice("已收到续检确认，进度以原检查为准。");
            await readCheck(currentRevision);
        } catch (cause) {
            if (currentRevision !== revision.current) return;
            const refused = cause instanceof CreationPlanApiError && [403, 404, 409, 422].includes(cause.status);
            if (refused) setPendingContinuation(null);
            setContinuationError(refused ? "这次续检未获受理，请查询原检查状态。" : "暂时无法确认是否已继续检查，请查询原检查状态。");
        } finally { if (currentRevision === revision.current) setContinuing(false); }
    }
    const stale = result && (result.stale || result.timeline_version_id !== versionId
        || (result.check_state === "done" && !outputUrl));
    const current = (!error || error === "start-unmatched") && !stale ? result : null;
    const seconds = current?.video_duration_seconds;
    const verifiedDuration = versionId && outputUrl && current?.check_state === "done"
        && !submitting && !continuing && !continuationError
        && typeof seconds === "number" && Number.isFinite(seconds) && seconds > 0
        ? { taskId, versionId, outputUrl, seconds } : null;
    const resultLabel = stale ? "旧检查已失效，请检查当前成片"
        : !current ? "正在读取检查结果" : current.check_state === "checking" ? "成片检查中"
            : current.check_state === "failed" ? "成片检查失败"
                : current.result_status === "issues_found" ? "成片发现问题"
                    : current.result_status === "unavailable" ? "部分检测不可用"
                        : current.result_status === "clean" ? "未发现确定性媒体问题" : "当前成片尚未检查";
    const label = error === "read" ? "检查结果读取失败" : error === "recovery" ? "原检查记录待核对"
        : error ? "检查是否开始待核对" : resultLabel;
    const renderContent = (close?: () => void) => <section className={styles.qualityCheck} aria-label="成片质量检查">
    <div className={styles.qualityHeading}><strong role="status" aria-label="成片质量检查状态">{label}</strong>
      {error ? <Button variant="outline" disabled={continuing || submitting} onClick={() => void readOriginalCheck()}>
        {continuing ? "正在核对检查状态…" : "查询原检查状态"}</Button>
        : <button className={styles.secondaryButton} type="button" disabled={!result || !outputUrl || submitting || continuing || pendingContinuation !== null || current?.check_state === "checking"} onClick={() => void check()}>重新检查成片</button>}</div>
    <p>检查黑帧、尾部截断、音频削波、起点时间戳错位和交付时长偏差；内容质量仍需人工确认。</p>
    {error === "read" ? <p role="alert">暂时无法读取成片检查结果，请重新查询。</p> : null}
    {error === "recovery" ? <p role="alert">暂时无法核对原检查记录，请重新查询。</p> : null}
    {error === "start" || error === "start-unmatched" ? <p role="alert">暂时无法确认成片检查是否已开始，请查询原检查状态。</p> : null}
    {error === "start-old" ? <p role="alert">只查到启动前的检查记录。这次检查是否已开始仍待核对。</p> : null}
    {error === "start-unmatched" && current ? <p>当前成片的检查记录：{resultLabel}。</p> : null}
    {current?.error && current.check_state !== "failed" ? <p role="alert">部分检查信息暂时无法读取。</p> : null}
    {!error && current?.continuation ? <section aria-label="原失败阶段续检">
      <h3>原失败阶段续检</h3>
      <p>失败阶段：{phaseLabels[current.continuation.phase] ?? current.continuation.phase}。已完成阶段：{current.continuation.completed_phases.map(phase => phaseLabels[phase] ?? phase).join("、") || "无"}。</p>
      <p>续检会保留已完成的阶段。重新检查会开始一次新的检查。</p>
      <p>{current.continuation.can_request ? "可以请求续检。提交后以原检查的实际进度为准。"
        : current.continuation.reason_code && continuationReasons[current.continuation.reason_code] || "当前不能请求原阶段续检。"}</p>
      <Button variant="outline" disabled={submitting || continuing || pendingContinuation !== null || !current.continuation.can_request || !current.continuation.failed_request_id || !current.check_id || continuedFrom === current.continuation.failed_request_id} onClick={() => void continuePhase()}>续检原失败阶段</Button>
    </section> : null}
    {pendingContinuation ? <p role="status">原阶段续检结果待核对，请查询原检查状态。</p> : null}
    {continuationNotice ? <p role="status">{continuationNotice}</p> : null}
    {continuationError ? <p role="alert">{continuationError}</p> : null}
    {!error && (current?.continuation || pendingContinuation || continuedFrom) ? <Button variant="outline" disabled={continuing || submitting} onClick={() => void readOriginalCheck()}>查询原检查状态</Button> : null}
    {current?.checked_at ? <small>检查时间：{new Date(current.checked_at).toLocaleString()}</small> : null}
    {current?.check_state === "done" && current.clipping_summary ? <div aria-label="音频削平摘要">
      <p>音频削平共 {current.clipping_summary.event_count} 段，累计 {current.clipping_summary.total_clipped_seconds} 秒。</p>
      {current.clipping_summary.findings_truncated ? <p>
        削平问题明细已限流至 {current.clipping_summary.findings_event_limit} 条，另有 {current.clipping_summary.findings_truncated_count} 段未逐条列出；总量包含这些事件。
      </p> : null}
      {current.clipping_summary.events_truncated ? <p>
        削平区间摘要仅保留 {current.clipping_summary.event_list_limit} 条，另有 {current.clipping_summary.truncated_event_count} 段未在区间摘要中列举；总量仍完整。
      </p> : null}
    </div> : null}
    {current?.check_state === "done" && current.black_frame_summary ? <div aria-label="黑帧摘要">
      <p>黑帧共 {current.black_frame_summary.event_count} 段，累计 {current.black_frame_summary.total_black_seconds} 秒。</p>
      {current.black_frame_summary.findings_truncated ? <p>
        黑帧问题明细已限流至 {current.black_frame_summary.findings_event_limit} 条，另有 {current.black_frame_summary.findings_truncated_count} 段未逐条列出；总量包含这些事件。
      </p> : null}
      {current.black_frame_summary.events_truncated ? <p>
        黑帧区间摘要仅保留 {current.black_frame_summary.event_list_limit} 条，另有 {current.black_frame_summary.truncated_event_count} 段未在区间摘要中列举；总量仍完整。
      </p> : null}
    </div> : null}
    {current?.findings.map((finding, index) => <article key={`${finding.kind}:${index}`}>
      <button type="button" onClick={() => { setDetailsOpen(false); onLocate(finding); close?.(); }}>
        定位 {finding.start_seconds.toFixed(2)}–{finding.end_seconds.toFixed(2)} 秒
      </button><strong>{findingLabels[finding.kind]}</strong><span>{finding.detail}</span>
    </article>)}
    {current?.unavailable.map((item, index) => <p key={`${item.kind}:${index}`}>
      检测不可用：{item.reason}</p>)}
  </section>;
  const review = renderReview?.(verifiedDuration);
  const summary = <span role={error || current?.check_state === "failed" ? "alert" : "status"} className={styles.qualitySummary}>{label}</span>;
  if (renderInlineDetails) return <>{review}{renderInlineDetails(renderContent, summary)}</>;
  return <>{review}{compact ? <section className={styles.compactQuality} aria-label="成片检查摘要">
    <Button variant="ghost" aria-haspopup="dialog" aria-expanded={detailsOpen} onClick={()=>setDetailsOpen(true)}>成片检查</Button>
    {summary}
    <HomeCardDialog kind="detail" title="成片质量检查" open={detailsOpen} onClose={()=>setDetailsOpen(false)}>{renderContent()}</HomeCardDialog>
  </section> : renderContent()}</>;
}
