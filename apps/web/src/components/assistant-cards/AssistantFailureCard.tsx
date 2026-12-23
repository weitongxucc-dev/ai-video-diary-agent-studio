"use client";

import { useState } from "react";
import Link from "next/link";
import { ArrowUpRight } from "lucide-react";
import { Button } from "../ui/button";
import { buttonClassName } from "../ui/button-styles";
import { cardText } from "./card-fields";

const serviceReasons = {
  model_billing_required: "模型服务因账户计费问题拒绝了这次请求。请到服务商平台核对余额和付费状态。",
  key_rejected: "这次未通过对话服务的身份验证。",
  address_unreachable: "这次没能连接到对话服务。",
  quota_exhausted: "对话服务已达到当前用量上限。",
} as const;
const interruptionReasons: Readonly<Record<string, string>> = {
  timeout: "等候回复太久，这次没有收到完整回答。",
  provider_unavailable: "对话服务暂时无法完成这次回复。",
  overloaded: "对话服务当前繁忙，这次没有收到完整回复。",
  rate_limited: "对话服务暂时无法接收更多请求。",
  runtime_missing: "这台设备暂时无法启动对话服务。",
};

type FailureAction = {label: string; run: (trigger: HTMLButtonElement) => void; working?: boolean; opensDialog?: boolean};
type FailureCardData = {
  kind: "failure" | "unknown" | "budget" | "service" | "stopped";
  title: string;
  reason: string;
  retained?: string;
  settings?: string;
};

// Failure receipts are plaintext, not assistant prose. Exclude technical or
// unrecognized diagnostics before they reach the screen (also in old history).
export function publicFailureReason(value: unknown) {
  const text = cardText(value, 260);
  return text && /\p{Script=Han}/u.test(text)
    && !/[a-z]|[<>`{}\\]|(?:^|[^\d])[45]\d{2}(?:[^\d]|$)|\d{6,}|(?:错误码|异常名|堆栈|日志|接口地址|内部编号|鉴权|服务端|请求体)/i.test(text)
    ? text : null;
}

export function failureCardData({ message, cause, knownReason, budgetReason, unknown, stopped, retained }: {
  message?: unknown; cause?: unknown; knownReason?: string | null; budgetReason?: string | null;
  unknown?: boolean; stopped?: boolean; retained?: string;
}): FailureCardData {
  if (unknown) return {kind: "unknown", title: "结果待确认", reason: knownReason ?? "目前还不能确认这次操作是否完成。", retained: budgetReason ?? undefined};
  if (budgetReason) return {kind: "budget", title: "付费步骤已暂停", reason: budgetReason, retained, settings: "/settings?section=runtime"};
  const reason = publicFailureReason(message);
  if (typeof cause === "string" && Object.hasOwn(serviceReasons, cause)) {
    return {kind: "service", title: cause === "model_billing_required" || cause === "quota_exhausted" ? "服务费用需核对" : "对话服务未接通",
      reason: knownReason ?? reason ?? serviceReasons[cause as keyof typeof serviceReasons], retained, settings: "/settings?section=model"};
  }
  if (stopped) return {kind: "stopped", title: "本轮已停止", reason: knownReason ?? "没有继续处理这条要求。", retained};
  if (typeof cause === "string" && Object.hasOwn(interruptionReasons, cause)) {
    return {kind: "service", title: "对话服务暂时中断", reason: reason ?? interruptionReasons[cause], retained};
  }
  return {kind: "failure", title: "这次回复已中断", reason: knownReason ?? reason ?? "没有收到完整回复，暂时无法确认具体原因。", retained};
}

export function AssistantFailureCard({ data, original, restore, action }: {
  data: FailureCardData; original?: string; restore?: () => void; action?: FailureAction;
}) {
  const [showOriginal, setShowOriginal] = useState(false);
  const [copyNotice, setCopyNotice] = useState("");
  const canRestore = Boolean(original && restore && data.kind !== "unknown");
  const hasPrimary = Boolean(data.settings || action);
  const recover = canRestore ? restore : () => { setShowOriginal(value => !value); setCopyNotice(""); };
  async function copyOriginal() {
    if (!original) return;
    try { await navigator.clipboard.writeText(original); setCopyNotice("原要求已复制"); }
    catch { setCopyNotice("未能复制，可以手动选中文字。"); }
  }

  return <section className="assistant-card assistant-failure-card" data-assistant-card="failure" aria-label={data.title}>
    <div className="assistant-card-heading" role={data.kind === "unknown" || data.kind === "stopped" ? "status" : "alert"}>
      <p>{data.reason}</p>
    </div>
    {data.retained ? <p className="assistant-card-meta">{data.retained}</p> : null}
    {data.settings || action || original ? <div className="assistant-card-actions">
      {data.settings ? <Link className={buttonClassName({variant: "default", className: "assistant-card-primary"})}
        href={data.settings}>{data.kind === "budget" ? "查看费用设置" : "前往服务设置"}<ArrowUpRight aria-hidden="true"/></Link> : action ?
        <Button type="button" className="assistant-card-primary" aria-busy={action.working} disabled={action.working}
          aria-haspopup={action.opensDialog ? "dialog" : undefined} onClick={event => action.run(event.currentTarget)}>{action.label}</Button> : null}
      {original && !hasPrimary ? <Button type="button" variant={hasPrimary ? "ghost" : "default"} onClick={recover}
        className={hasPrimary ? "assistant-card-secondary" : "assistant-card-primary"}
        aria-expanded={canRestore ? undefined : showOriginal}>
        {canRestore ? "恢复到输入框" : showOriginal ? "收起原要求" : "查看原要求"}
      </Button> : null}
    </div> : null}
    {showOriginal && original ? <div className="assistant-card-original">
      <p>{original}</p><Button type="button" variant="ghost" onClick={() => void copyOriginal()}>复制原要求</Button>
      {copyNotice ? <span role="status">{copyNotice}</span> : null}
    </div> : null}
  </section>;
}
