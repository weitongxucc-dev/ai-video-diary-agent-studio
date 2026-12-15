"use client";
import { creationTaskFailureReason, creationTaskRepairAction } from "@/lib/creation-task-status";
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
    const publicReason = creationTaskFailureReason(reason ?? impact ?? null, stage);
    const heading = reviewFailure && publicReason !== reason
        ? "文案核查未完成，暂时无法判断是否通过。" : publicReason;
    const recovery = creationTaskRepairAction(repair ?? null);
    return <section className={styles.blocker} role="alert" aria-label={label}>
    <AlertCircle size={16}/><div className={styles.issueBody}>
      <strong>{title ?? heading ?? "这次操作没有完成"}</strong>
      {title && reason && reason === heading ? <p>{reason}</p> : null}
      {(title || reviewFailure || showRecovery) && impact ? <p>{impact}</p> : null}
      {showRecovery && recovery ? <p>{recovery}</p> : reviewFailure && repair ? <p>{repair}</p> : null}
      {children}
      {!showRecovery && !reviewFailure && recovery && recovery !== repair ? <p>{recovery}</p> : null}
    </div>
  </section>;
}
