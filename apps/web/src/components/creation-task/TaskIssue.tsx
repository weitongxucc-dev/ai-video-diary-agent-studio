"use client";
import { creationTaskFailureReason, creationTaskRepairAction, stageFailureFeedback } from "@/lib/creation-task-status";
import { AlertCircle } from "lucide-react";
import { type ReactNode } from "react";
import styles from "../CreationTaskWorkspace.module.css";
export function TaskIssue({ stage, reason, impact, repair, code, label, title, showRecovery, children }: {
    stage: string;
    reason: string | null;
    impact?: string | null;
    repair?: string | null;
    code?: string | null;
    label?: string;
    title?: string;
    showRecovery?: boolean;
    children?: ReactNode;
}) {
    const reviewFailure = ["script_review_invalid", "script_fact_unsupported", "script_goal_conflict"].includes(code ?? "");
    const stageFeedback = showRecovery !== undefined || reviewFailure ? stageFailureFeedback(stage, reason, impact) : null;
    const publicReason = stageFeedback?.reason ?? creationTaskFailureReason(reason ?? impact ?? null, stage);
    const publicImpact = stageFeedback ? stageFeedback.impact : impact;
    const heading = reviewFailure && publicReason !== reason
        ? "文案核查未完成，暂时无法判断是否通过。" : publicReason;
    const recovery = creationTaskRepairAction(repair ?? null);
    return <section className={styles.blocker} role="alert" aria-label={label}>
    <AlertCircle size={16}/><div className={styles.issueBody}>
      <strong>{title ?? heading ?? "这次操作没有完成"}</strong>
      {title && reason && reason === heading ? <p>{reason}</p> : null}
      {(title || reviewFailure || showRecovery) && publicImpact ? <p>{publicImpact}</p> : null}
      {recovery && (showRecovery || reviewFailure) ? <p>{recovery}</p> : null}
      {children}
    </div>
  </section>;
}
