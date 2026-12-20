"use client";

import { Activity, ArrowRight, RotateCw } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { getAgentRunHome, getAgentRunTrajectory } from "@/lib/api";
import type { AgentRunDiagnostics, AgentRunHomeCard, AgentRunHomeGroup } from "@/lib/types/agent-runs";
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

export function AgentRunHomePanel({ enabled = true }: { enabled?: boolean }) {
  const [groups, setGroups] = useState<Record<AgentRunHomeGroup, AgentRunHomeCard[]> | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const [selected, setSelected] = useState<AgentRunHomeCard | null>(null);
  const [diagnostics, setDiagnostics] = useState<AgentRunDiagnostics | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError(false);
    try {
      const response = await getAgentRunHome();
      setGroups(response.groups);
    } catch {
      setError(true);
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
    setDetailLoading(true);
    try {
      const response = await getAgentRunTrajectory(card.run_id);
      setDiagnostics(response.diagnostics);
    } catch {
      setDiagnostics(null);
    } finally {
      setDetailLoading(false);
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
            {card.parent_run_id ? "接续自上一轮" : null}
          </span>
        </button>)}</div>
      </div>;
    })}</div> : null}
    {selected ? <HomeCardDialog kind="detail" title={selected.title} onClose={() => { setSelected(null); setDiagnostics(null); }}>
      <div className={styles.detail}>
        <div className={styles.detailState}><span className={styles.state} data-state={selected.state}>{selected.display_state}</span>{selected.waiting_reason ? <span>{selected.waiting_reason}</span> : null}</div>
        {detailLoading ? <p role="status">正在读取这次运行的详情…</p> : diagnostics ? <>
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
          {diagnostics.failure_reasons.length ? <div className={styles.notice}><strong>需要核对</strong><p>{diagnostics.failure_reasons.join("；")}</p></div> : null}
          {diagnostics.resource_wait ? <div className={styles.notice}><strong>{resourceWaitLabel(diagnostics.resource_wait.state)}</strong><p>{diagnostics.resource_wait.wait_reason ?? "这次运行正在等待本机资源满足制作条件。"}</p></div> : null}
          {diagnostics.model_request_count ? <p className={styles.subtle}>用量记录：已确认 {diagnostics.usage_status_counts.known ?? 0} 次，估算 {diagnostics.usage_status_counts.estimated ?? 0} 次，待核对 {diagnostics.usage_status_counts.unknown ?? 0} 次。</p> : null}
          {diagnostics.model_names.length ? <p className={styles.subtle}>使用的模型：{diagnostics.model_names.join("、")}</p> : null}
          {selected.parent_run_id ? <p className={styles.subtle}>这是上一轮运行完成后的自动接续。</p> : null}
        </> : <p role="status">暂时无法读取这次运行的详情，请稍后重试。</p>}
      </div>
    </HomeCardDialog> : null}
  </section>;
}
