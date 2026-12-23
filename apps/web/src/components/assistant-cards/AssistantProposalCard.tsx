"use client";

import { Check, Scissors } from "lucide-react";
import { Button } from "../ui/button";
import { cardIdentity, cardText, record } from "./card-fields";

const proposalStates = ["proposed", "confirmed", "rejected", "expired"] as const;
type ProposalState = typeof proposalStates[number];

function proposalState(value: unknown): ProposalState | undefined {
  return proposalStates.find(state => state === value);
}

function duration(value: unknown) {
  const detail = record(value)?.detail;
  if (typeof detail !== "string") return null;
  const match = /^(\d+(?:\.\d+)?)\s*秒$/.exec(detail.trim());
  const seconds = match ? Number(match[1]) : NaN;
  return Number.isFinite(seconds) ? `${Number(seconds.toFixed(2))} 秒` : null;
}

function rangeCount(value: unknown) {
  if (!Array.isArray(value) || !value.length || !value.every(range => Array.isArray(range) && range.length === 2
    && Number.isSafeInteger(range[0]) && Number.isSafeInteger(range[1]) && range[0] >= 0 && range[1] > range[0])) return null;
  return value.length;
}

export function proposalCardData(value: unknown, owner: { taskId: string; workspaceId: string }) {
  const proposal = record(record(value)?.proposal);
  const preview = record(proposal?.preview);
  const state = proposalState(proposal?.status);
  if (!proposal || !state || !cardIdentity(proposal.id) || proposal.task_id !== owner.taskId
    || proposal.workspace_id !== owner.workspaceId) return null;
  const summary = cardText(proposal.summary);
  if (state === "proposed" && (!summary || !preview)) return null;
  const operation = record(proposal.operation);
  const rangeEdit = operation?.operation_type === "RemoveTimelineRanges" ? record(record(operation.payload)?.range_edit) : null;
  const before = duration(preview?.before), after = duration(preview?.after);
  const count = rangeCount(rangeEdit?.removed_ranges_ms);
  const reasons = typeof rangeEdit?.reason === "string" ? rangeEdit.reason.split(/[；\n]/).flatMap(reason => {
    const text = cardText(reason, 180);
    return text && /\p{Script=Han}/u.test(text) ? [text] : [];
  }) : [];
  const beforeDetail = before ? null : cardText(record(preview?.before)?.detail, 140);
  const afterDetail = after ? null : cardText(record(preview?.after)?.detail, 140);
  return {id: proposal.id, state, summary, duration: before && after ? `${before} → ${after}` : null,
    count, reasons, beforeDetail, afterDetail};
}

type ProposalCardData = NonNullable<ReturnType<typeof proposalCardData>>;

export function AssistantProposalCard({ data, onReview, onResult, busy = false }: {
  data: ProposalCardData; onReview?: () => void; onResult?: () => void; busy?: boolean;
}) {
  if (data.state !== "proposed") {
    const label = {confirmed: "修改已应用并保存到草稿", expired: "原修改方案已过期", rejected: "修改方案已放弃"}[data.state];
    return <div className="assistant-card-receipt" data-assistant-card="proposal"><Check aria-hidden="true"/>
      <span>{label}</span>{data.state === "confirmed" && onResult ? <> · <Button variant="ghost" type="button" onClick={onResult}>查看版本</Button></> : null}
    </div>;
  }
  const reasons = data.reasons;
  return <section className="assistant-card assistant-proposal-card" data-assistant-card="proposal" aria-label="待确认的修改方案">
    <div className="assistant-card-heading"><Scissors aria-hidden="true"/><div><h3>修改方案待确认</h3>{data.summary ? <p>{data.summary}</p> : null}</div></div>
    {data.duration || data.count ? <dl className="assistant-proposal-facts">
      {data.duration ? <div><dt>预计时长</dt><dd>{data.duration}</dd></div> : null}
      {data.count ? <div><dt>删减段数</dt><dd>{data.count} 段</dd></div> : null}
    </dl> : null}
    {reasons.length ? <ul aria-label="删减理由">{reasons.slice(0, 3).map((reason, index) => <li key={index}>{reason}</li>)}</ul> : null}
    {reasons.length > 3 || data.beforeDetail || data.afterDetail ? <details className="assistant-card-details">
      <summary>查看详情</summary>
      {data.beforeDetail ? <p>修改前：{data.beforeDetail}</p> : null}
      {data.afterDetail ? <p>修改后：{data.afterDetail}</p> : null}
      {reasons.length > 3 ? <ul>{reasons.slice(3).map((reason, index) => <li key={index}>{reason}</li>)}</ul> : null}
    </details> : null}
    <p className="assistant-card-meta">当前草稿未改变。应用后可撤销。</p>
    {onReview ? <div className="assistant-card-actions"><Button type="button" className="assistant-card-primary"
      onClick={onReview} disabled={busy}>{busy ? "正在读取方案…" : "查看并应用方案"}</Button></div> : null}
  </section>;
}
