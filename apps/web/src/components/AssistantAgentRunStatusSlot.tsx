"use client";

import type { AgentRunTrajectory } from "@/lib/types/agent-runs";
import styles from "./AssistantAgentRunStatusSlot.module.css";

type PublicStatus = {
  state: string;
  label: string;
  progress: number | null;
};

const labels: Record<string, string> = {
  created: "准备开始",
  planning: "正在准备",
  running: "正在处理",
  retrying: "正在重试",
  needs_confirmation: "等你决定",
  waiting_user: "等你决定",
  waiting_resource: "等待资源",
  interrupted: "等待恢复",
  succeeded: "已完成",
  failed: "本轮未完成",
  cancelled: "已停止",
  unknown: "正在核对结果",
};

export function publicAgentRunStatus(trajectory: AgentRunTrajectory): PublicStatus {
  const state = trajectory.run.state;
  const progress = state === "running" || state === "planning" || state === "retrying" || state === "waiting_resource"
    ? trajectory.run.progress > 0 && trajectory.run.progress < 100 ? trajectory.run.progress : null
    : null;
  return { state, label: labels[state] ?? "正在核对结果", progress };
}

export function AssistantAgentRunStatusSlot({
  trajectory,
  onOpenDetails,
}: {
  trajectory: AgentRunTrajectory | null | undefined;
  onOpenDetails?: () => void;
}) {
  if (!trajectory) return null;
  const status = publicAgentRunStatus(trajectory);
  return <div className={styles.slot} data-state={status.state} role="status" aria-live="polite">
    <span className={styles.dot} aria-hidden="true" />
    <span className={styles.label}>{status.label}</span>
    {status.progress !== null ? <span className={styles.progress}>{status.progress}%</span> : null}
    {onOpenDetails ? <button className={styles.details} type="button" onClick={onOpenDetails}>查看详情</button> : null}
  </div>;
}
