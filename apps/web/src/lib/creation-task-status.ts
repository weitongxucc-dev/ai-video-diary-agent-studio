import type { CreationTask } from "@/lib/types";

export type CreationTaskStatusTone = "idle" | "running" | "warning" | "success" | "danger";

type CreationTaskStatusPresentation = {
  label: string;
  stageLabel: string;
  tone: CreationTaskStatusTone;
};

const stageNames: Record<CreationTask["stage"], string> = {
  topic: "选题",
  script: "文案",
  narration: "配音",
  montage: "视频剪辑",
  review: "检查成片",
};

export function creationTaskShortStatus(status: CreationTask["stage_status"] | "needs_action", stage: string): string {
  const name = Object.hasOwn(stageNames, stage) ? stageNames[stage as CreationTask["stage"]] : "任务";
  const shortName = stage === "montage" ? "剪辑" : stage === "review" ? "成片检查" : name;
  if (status === "running") return `正在${shortName}`;
  if (status === "waiting_for_user") return stage === "review" ? "成片待检查" : `${shortName}待确认`;
  if (status === "completed") return `${shortName}已完成`;
  if (status === "not_started") return `${shortName}待开始`;
  if (status === "needs_action") return `${shortName}待处理`;
  return stage === "topic" ? "选题未生成" : `${shortName}未完成`;
}

export function creationTaskFailureReason(reason: string | null, stage: string): string | null {
  if (!reason) return null;
  const technical = /\b(?:JSON|schema|payload|Traceback|TypeError|ValueError|ECONNREFUSED|ENOTFOUND)\b|\bHTTP\s*\d+|\b[a-z]+(?:_[a-z0-9]+)+\b|\/(?:Users|Volumes|private)\//i.test(reason);
  if (!technical) return reason;
  return failureForStage(stage);
}

function failureForStage(stage: string): string {
  const names: Record<string, string> = {
    topic: "选题没有生成成功",
    script: "文案没有生成成功",
    narration: "配音没有完成",
    montage: "视频剪辑没有完成",
    review: "成片检查没有完成",
  };
  return names[stage] ?? "这一步没有完成";
}

// A failed stage may contain text from an external service. Only the product's
// named outcomes can be shown in the work area, including the accessibility tree.
const stageReasons = new Set([
  "文字模型服务拒绝了文案请求。", "文字模型服务拒绝了选题请求。", "文字模型连接失败。",
  "本次自动化已暂停。", "这份资料暂时不可用，请重新选择。", "输出磁盘写入失败",
  "文字服务未完整返回本次文案候选。", "新版本检查失败",
]);
const stageImpacts = new Set([
  "未生成压缩后的文案。", "本次送审稿未保存，原采用内容保留。", "未生成文案。", "未生成选题候选。",
  "未保存无效选题。", "没有保存新的音频。", "未生成新的成片。", "当前创作任务未生成配音，未调用声音模型。",
]);

export function stageFailureFeedback(stage: string, reason?: string | null, impact?: string | null) {
  return {
    reason: reason && stageReasons.has(reason) ? reason : failureForStage(stage),
    impact: impact && stageImpacts.has(impact) ? impact : null,
  };
}

// Persisted failures can come from several services. Only project known recovery
// instructions. An unknown result is never permission to submit another request.
const taskRecovery = new Map<string, string>([
  ["检查模型的 JSON 输出能力或更换兼容模型后重试。", "可以重新尝试；仍未完成时，到设置检查对话服务。"],
  ["检查模型的 JSON 输出能力", "请到设置检查对话服务。"],
  ["检查模型 JSON 输出结构后重试。", "请到设置检查对话服务。"],
  ["文案预计时长超过创作方案上限，请先压缩并重新确认文案", "缩短文案后重新确认。"],
  ["文案预计时长超过创作方案上限，请先压缩并重新确认文案。", "缩短文案后重新确认。"],
  ["重新预检并选择已授权的中文声音版本。", "请选择已获授权的中文声音。"],
  ["在本机运行时设置中填写有效的 OpenAI-compatible 地址和模型标识。", "请到设置检查对话服务。"],
]);
const publicRecovery = new Set([
  "重新开启安排后继续。", "手动修订并重新确认文案。", "核对资料引用后重试。", "重新选择声音。", "选择可写位置后重试",
  "检查模型服务状态、账号权限或请求配额后重试。", "检查输出目录的可用空间后继续制作。",
  "检查磁盘空间后重新生成", "检查模型服务后重试。", "打开任务确认", "核对原报告格式后重新核查，不能改写正文试探。",
  "缩短已授权文字摘录后重试。", "重新读取当前工作区已授权的文字资料。", "查看设备状态后重试",
]);

export function creationTaskRepairAction(action: string | null): string | null {
  if (!action) return null;
  if (publicRecovery.has(action)) return action;
  return taskRecovery.get(action) ?? "请在作品中核对当前步骤和可用操作。";
}

export function creationTaskStatusPresentation(stageStatus: CreationTask["stage_status"], stage: CreationTask["stage"] = "topic"): CreationTaskStatusPresentation {
  const stageName = stageNames[stage];
  if (stageStatus === "not_started") return { label: "等待开始", stageLabel: `${stageName}：未开始`, tone: "idle" };
  if (stageStatus === "running") return { label: `${stageName}处理中`, stageLabel: `${stageName}：处理中`, tone: "running" };
  if (stageStatus === "waiting_for_user") return { label: "等待确认", stageLabel: `${stageName}：等待确认`, tone: "warning" };
  if (stageStatus === "completed") return { label: "已完成", stageLabel: `${stageName}：已完成`, tone: "success" };
  return { label: "需要处理", stageLabel: `${stageName}：需要处理`, tone: "danger" };
}

const waitingText: Record<string, string> = {
    device_profile_unprepared: "请先在电脑上完成制作准备。",
    queue_submission_pending: "正在确认是否已排队，请稍后再查看。",
    dependency: "请等待上一步完成或设备就绪。",
    owner_unknown: "当前成员或任务归属暂不能核实。",
    authorization_lost: "当前任务授权已变化，请核对权限。",
    input_stale: "文案或制作要求已变化，请重新确认。",
    scheduled_time: "等待指定开始时间。",
    outside_window: "当前不在选择的执行时段内。",
    activity_unknown: "暂不能确认设备是否空闲。",
    device_active: "设备有人正在播放、录音或编辑。",
    resource_unknown: "暂不能确认设备资源是否足够。",
    resource_busy: "本机资源检查尚未通过，正在等待满足制作条件。",
    resource_pressure: "本机资源暂时不足，等待恢复。",
    retry_not_before: "等待下次可重试时间。",
    recovered: "设备恢复后等待重新核验。",
};

export function deviceWaitMessage(reason: string | null | undefined): string | null {
    return reason && Object.hasOwn(waitingText, reason) ? waitingText[reason] : null;
}
