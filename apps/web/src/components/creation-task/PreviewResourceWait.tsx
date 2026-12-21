import { taskMediaResourceCheckLabel } from "@/lib/api/task-media";
import type { ResourceAdmissionReceipt } from "@/lib/types/task-edits";

export function PreviewResourceWait({ receipt, className }: { receipt: ResourceAdmissionReceipt; className?: string }) {
  const historical = receipt.context === "history";
  const checked = new Date(receipt.checked_at);
  return <details className={className} open={!historical}>
    <summary>{historical ? "历史资源检查" : "本次预览的首次资源检查"}</summary>
    <p>首次检查时间 {Number.isFinite(checked.getTime())
      ? <time dateTime={receipt.checked_at}>{checked.toLocaleString("zh-CN", { timeZone: "UTC", hour12: false })} UTC</time>
      : "未知"}</p>
    <p>采样窗口 {receipt.observed_interval_seconds == null
      ? "未知" : `${receipt.observed_interval_seconds.toLocaleString("zh-CN", { maximumFractionDigits: 3 })} 秒`}</p>
    <p>{receipt.summary}</p>
    {receipt.checks.length ? <ul aria-label="预览资源检查数值">
      {receipt.checks.map(check => <li key={check.metric}>{taskMediaResourceCheckLabel(check)}</li>)}
    </ul> : null}
    {!historical ? <p>{receipt.repair_action}</p> : null}
  </details>;
}
