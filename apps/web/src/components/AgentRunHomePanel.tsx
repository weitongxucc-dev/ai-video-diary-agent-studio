"use client";

import { Activity, ArrowRight, RotateCw } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { ApiRequestError, getAgentRunHome, getAgentRunTrajectory, reconcileAgentRun } from "@/lib/api";
import type { AgentRunDiagnostics, AgentRunEvent, AgentRunHomeCard, AgentRunHomeGroup, AgentRunStep, AgentRunTrajectory } from "@/lib/types/agent-runs";
import { HomeCardDialog } from "./HomeCardDialog";
import styles from "./AgentRunHomePanel.module.css";

const groupLabels: Array<[AgentRunHomeGroup, string]> = [
  ["needs_user_decision", "需要你处理"],
  ["running", "正在发生"],
  ["pending", "等待处理"],
  ["recent_completed", "最近完成"],
  ["automation_results", "自动任务结果"],
  ["failed_unknown", "需要核对"],
];

function resourceWaitLabel(state: string) {
  return {
    waiting: "等待设备资源",
    blocked: "等待设备资源",
    granted: "已安排执行",
    yield_requested: "等待设备释放",
    done: "资源已释放",
  }[state] ?? "正在核对资源状态";
}

function compactCount(value: number, label: string) {
  return value > 0 ? `${value} ${label}` : null;
}

function activityLabel(event: AgentRunEvent) {
  if (event.event_type === "model.requested") return "开始理解目标";
  if (event.event_type === "model.completed") return "完成理解与规划";
  if (event.event_type === "tool.started") return "开始处理素材";
  if (event.event_type === "tool.completed") return "完成一次处理";
  if (event.event_type === "tool.failed") return "处理遇到问题";
  if (event.event_type === "run.waiting") {
    return event.summary?.reason === "confirmation_required" ? "等待你的确认" : "等待设备资源";
  }
  if (event.event_type === "run.resumed") return "继续处理";
  if (event.event_type === "output.observed") return "已记录结果";
  if (event.event_type === "evaluation.recorded") return "正在核对结果";
  return "更新运行状态";
}

function statusLabel(status: string | null) {
  return {
    requested: "准备中",
    completed: "已完成",
    succeeded: "已完成",
    failed: "未完成",
    waiting: "等待处理",
    running: "进行中",
    unknown: "待核对",
  }[status ?? ""] ?? "已记录";
}

function runDisplayState(state: string) {
  return {
    created: "等待开始",
    planning: "正在准备",
    running: "进行中",
    needs_confirmation: "等待你的决定",
    waiting_user: "等待你的决定",
    waiting_resource: "等待处理",
    interrupted: "等待恢复",
    unknown: "结果未知",
    succeeded: "已完成",
    failed: "未完成",
    cancelled: "已停止",
  }[state] ?? "正在核对";
}

function stepLabel(step: AgentRunStep) {
  if (step.kind === "tool_call" || step.tool) return "处理素材";
  if (step.kind === "job") return "制作作业";
  if (step.kind === "timeline_edit") return "更新作品版本";
  if (step.kind === "output_observation") return "核对输出";
  return step.title || "助手处理";
}

function formatTime(value: string | null) {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function reconciliationErrorMessage(error: unknown) {
  if (error instanceof ApiRequestError && error.status === 404) return "这次运行已经无法读取，请刷新运行列表后再查看。";
  if (error instanceof ApiRequestError && error.status === 409) return "这次运行还不能核对，当前结果尚未准备好，请稍后重新读取。";
  return "暂时无法核对这次运行，请稍后再试。";
}

function StepTree({ steps, depth = 0 }: { steps: AgentRunStep[]; depth?: number }) {
  return <>
    {steps.map(step => <div className={styles.stepRow} key={step.step_id} style={{ marginLeft: `${Math.min(depth, 3) * 14}px` }}>
      <span className={styles.stepDot} aria-hidden />
      <div className={styles.stepBody}>
        <div className={styles.stepHeading}><strong>{stepLabel(step)}</strong><span>{statusLabel(step.status)}</span></div>
        {step.tool?.failure_reason ? <p>{step.tool.failure_reason}</p> : null}
        {step.duration_ms != null ? <small>{step.duration_ms} 毫秒</small> : null}
      </div>
      {step.children.length ? <div className={styles.stepChildren}><StepTree steps={step.children} depth={depth + 1} /></div> : null}
    </div>)}
  </>;
}

function TechnicalDetails({ diagnostics }: { diagnostics: AgentRunDiagnostics }) {
  return <details className={styles.technicalDetails}>
    <summary>技术细节</summary>
    <dl className={styles.facts}>
      <div><dt>执行轮次</dt><dd>{diagnostics.attempt_count}</dd></div>
      <div><dt>恢复次数</dt><dd>{diagnostics.recovery_count}</dd></div>
      <div><dt>模型请求</dt><dd>{diagnostics.model_request_count}</dd></div>
      <div><dt>模型重试</dt><dd>{diagnostics.model_retry_count}</dd></div>
      <div><dt>工具调用</dt><dd>{diagnostics.tool_call_count}</dd></div>
      <div><dt>后台作业</dt><dd>{diagnostics.job_count}</dd></div>
      <div><dt>已观察输出</dt><dd>{diagnostics.output_observed_count}</dd></div>
      <div><dt>时间线版本</dt><dd>{diagnostics.timeline_version_count}</dd></div>
    </dl>
    {diagnostics.model_request_count ? <p className={styles.subtle}>用量记录：已确认 {diagnostics.usage_status_counts.known ?? 0} 次，估算 {diagnostics.usage_status_counts.estimated ?? 0} 次，待核对 {diagnostics.usage_status_counts.unknown ?? 0} 次。</p> : null}
    {diagnostics.model_names.length ? <p className={styles.subtle}>使用的模型：{diagnostics.model_names.join("、")}</p> : null}
  </details>;
}

function TrajectoryDetail({ trajectory }: { trajectory: AgentRunTrajectory }) {
  const events = [...trajectory.events].sort((left, right) => left.sequence - right.sequence);
  return <div className={styles.trajectory}>
    <section>
      <h3>执行过程</h3>
      {events.length ? <div className={styles.eventList} aria-label="执行过程">
        {events.map(event => <div className={styles.eventRow} key={event.event_id}>
          <time>{formatTime(event.occurred_at)}</time>
          <span className={styles.eventDot} aria-hidden />
          <div><strong>{activityLabel(event)}</strong><span>{statusLabel(event.status)}</span></div>
        </div>)}
      </div> : <p className={styles.emptyDetail}>当前还没有可展示的过程记录。</p>}
    </section>
    {trajectory.attempts.length ? <section>
      <h3>处理轮次</h3>
      <div className={styles.attemptList}>
        {trajectory.attempts.map(attempt => <div className={styles.attempt} key={attempt.attempt_id}>
          <div className={styles.stepHeading}><strong>第 {attempt.attempt_number} 轮</strong><span>{statusLabel(attempt.status)}</span></div>
          {attempt.steps.length ? <StepTree steps={attempt.steps} /> : <p className={styles.emptyDetail}>这一轮暂时没有可展开的步骤。</p>}
        </div>)}
      </div>
    </section> : null}
    {trajectory.jobs.length ? <section>
      <h3>后台制作</h3>
      <div className={styles.jobList}>
        {trajectory.jobs.map(job => <div className={styles.jobRow} key={job.job_id}><strong>制作作业</strong><span>{job.progress != null ? `${job.progress}%` : statusLabel(job.status)}</span></div>)}
      </div>
    </section> : null}
    <p className={styles.subtle}>{trajectory.consistency.reason ?? trajectory.consistency.label}</p>
    <TechnicalDetails diagnostics={trajectory.diagnostics} />
  </div>;
}

export function AgentRunHomePanel({ enabled = true }: { enabled?: boolean }) {
  const [groups, setGroups] = useState<Record<AgentRunHomeGroup, AgentRunHomeCard[]> | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const [selected, setSelected] = useState<AgentRunHomeCard | null>(null);
  const [diagnostics, setDiagnostics] = useState<AgentRunDiagnostics | null>(null);
  const [trajectory, setTrajectory] = useState<AgentRunTrajectory | null>(null);
  const [detailTab, setDetailTab] = useState<"overview" | "trajectory">("overview");
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState(false);
  const [reconcileLoading, setReconcileLoading] = useState(false);
  const [reconcileError, setReconcileError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(false);
    try {
      const response = await getAgentRunHome();
      setGroups(response.groups);
      return response;
    } catch {
      setError(true);
      return null;
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { if (enabled) void load(); }, [enabled, load]);

  const cards = useMemo(() => groupLabels.flatMap(([group, label]) =>
    (groups?.[group] ?? []).map(card => ({ group, label, card }))
  ), [groups]);

  async function openDetails(card: AgentRunHomeCard) {
    setSelected(card);
    setDiagnostics(null);
    setTrajectory(null);
    setDetailError(false);
    setReconcileError(null);
    setDetailTab("overview");
    setDetailLoading(true);
    try {
      const response = await getAgentRunTrajectory(card.run_id);
      setDiagnostics(response.diagnostics);
      setTrajectory(response);
    } catch {
      setDiagnostics(null);
      setDetailError(true);
    } finally {
      setDetailLoading(false);
    }
  }

  async function reconcileSelectedRun() {
    if (!selected || !trajectory?.reconcile_available || reconcileLoading) return;
    setReconcileLoading(true);
    setReconcileError(null);
    try {
      const response = await reconcileAgentRun(selected.run_id);
      setTrajectory(response);
      setDiagnostics(response.diagnostics);
      const refreshed = await load();
      const refreshedCard = refreshed && groupLabels.flatMap(([group, label]) =>
        (refreshed.groups[group] ?? []).map(card => ({ group, label, card }))
      ).find(item => item.card.run_id === selected.run_id)?.card;
      setSelected(current => current ? refreshedCard ?? {
        ...current,
        state: response.run.state,
        display_state: runDisplayState(response.run.state),
        progress: response.run.progress,
        waiting_reason: response.run.waiting_reason,
      } : current);
    } catch (error) {
      setReconcileError(reconciliationErrorMessage(error));
    } finally {
      setReconcileLoading(false);
    }
  }

  if (!enabled || (!loading && !error && cards.length === 0)) return null;

  return <section className={styles.panel} aria-label="智能运行概览">
    <div className={styles.heading}>
      <div className={styles.title}><Activity aria-hidden size={16} /><h2>智能运行</h2><span>正在处理的目标与最近结果</span></div>
      <button className={styles.refresh} type="button" onClick={() => void load()} disabled={loading} aria-label="刷新智能运行"><RotateCw aria-hidden size={14} />刷新</button>
    </div>
    {loading && !groups ? <p className={styles.message} role="status">正在读取运行进度…</p> : null}
    {error && !groups ? <div className={styles.message} role="alert"><span>暂时无法读取智能运行。</span><button type="button" onClick={() => void load()}>重新读取</button></div> : null}
    {cards.length ? <div className={styles.groups}>{groupLabels.map(([group, label]) => {
      const items = groups?.[group] ?? [];
      if (!items.length) return null;
      return <div className={styles.group} key={group}>
        <h3>{label}<span>{items.length}</span></h3>
        <div className={styles.cards}>{items.slice(0, 4).map(card => <button key={card.run_id} className={styles.card} type="button" onClick={() => void openDetails(card)}>
          <span className={styles.cardTop}><strong>{card.title}</strong><ArrowRight aria-hidden size={14} /></span>
          <span className={styles.state} data-state={group}>{card.display_state}</span>
          <span className={styles.meta}>
            {card.progress > 0 && card.progress < 100 ? `${card.progress}%` : null}
            {compactCount(card.recovery_count, "次恢复")}
            {card.parent_run_id ? "自动接续" : null}
          </span>
        </button>)}</div>
      </div>;
    })}</div> : null}
    {selected ? <HomeCardDialog kind="detail" title={selected.title} onClose={() => { setSelected(null); setDiagnostics(null); setTrajectory(null); setDetailError(false); setReconcileError(null); }}>
      <div className={styles.detail}>
        <div className={styles.detailState}><span className={styles.state} data-state={selected.state}>{selected.display_state}</span>{selected.waiting_reason ? <span>{selected.waiting_reason}</span> : null}</div>
        {!detailLoading && trajectory ? <div className={styles.detailTabs} role="tablist" aria-label="运行详情视图">
          <button type="button" role="tab" aria-selected={detailTab === "overview"} onClick={() => setDetailTab("overview")}>概览</button>
          <button type="button" role="tab" aria-selected={detailTab === "trajectory"} onClick={() => setDetailTab("trajectory")}>轨迹</button>
        </div> : null}
        {detailLoading ? <p role="status">正在读取这次运行的详情…</p> : diagnostics && trajectory && detailTab === "trajectory" ? <TrajectoryDetail trajectory={trajectory} /> : diagnostics ? <>
          {trajectory?.reconcile_available ? <div className={styles.reconcileNotice} role="status">
            <span>结果还需要再核对。</span>
            <button type="button" onClick={() => void reconcileSelectedRun()} disabled={reconcileLoading}>{reconcileLoading ? "正在核对…" : "重新核对结果"}</button>
            {reconcileError ? <p role="alert">{reconcileError}</p> : null}
          </div> : null}
          {diagnostics.failure_reasons.length ? <div className={styles.notice}><strong>需要核对</strong><p>{diagnostics.failure_reasons.join("；")}</p></div> : null}
          {diagnostics.resource_wait ? <div className={styles.notice}><strong>{resourceWaitLabel(diagnostics.resource_wait.state)}</strong><p>{diagnostics.resource_wait.wait_reason ?? "这次运行正在等待本机资源满足制作条件。"}</p></div> : null}
          {selected.parent_run_id ? <p className={styles.subtle}>这是原要求的自动接续。</p> : null}
        </> : <div className={styles.message} role="alert"><span>{detailError ? "暂时无法读取这次运行的详情。" : "暂时无法确认这次运行的详情。"}</span><button type="button" onClick={() => void openDetails(selected)} disabled={detailLoading}>{detailLoading ? "正在读取…" : "重新读取详情"}</button></div>}
      </div>
    </HomeCardDialog> : null}
  </section>;
}
