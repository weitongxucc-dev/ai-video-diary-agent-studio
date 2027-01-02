"use client";

import { useEffect, useRef, useState } from "react";
import { Activity, AudioLines, ChevronRight, Clapperboard, FileText, Images, Layers2, LoaderCircle } from "lucide-react";
import { getAssistantTurnTrace } from "@/lib/api";
import { getTaskJobTiming, type TaskJobTiming } from "@/lib/api/creation-tasks";
import type { AssistantConversationTurn, AssistantToolFailure } from "@/lib/types";
import type { AssistantInputReceipt, AssistantTraceEvent, AssistantTurnTrace } from "@/lib/types/assistant";
import type { OriginalProductionJob } from "./creation-task/assistant-result-location";
import { publicAgentRunStatus } from "./AssistantAgentRunStatusSlot";
import type { AgentRunTrajectory } from "@/lib/types/agent-runs";
import { Button } from "./ui/button";

type TurnTool = {
  id: number;
  label: string;
  target?: string;
  startedAt?: string;
  state: "running" | "waiting" | "succeeded" | "failed" | "cancelled" | "unreturned";
  progress?: number;
  summary?: string;
  failure?: AssistantToolFailure;
};

type TurnBlock =
  | { kind: "text"; key: string; text: string; final?: boolean }
  | { kind: "tools"; key: string; tools: TurnTool[] }
  | { kind: "result"; key: string }
  | { kind: "input"; key: string; item: AssistantInputReceipt }
  | { kind: "notice"; key: string; state: "unknown" | "error" };

function hostPreflightTools(events: AssistantConversationTurn["events"]) {
  const ids = new Set([0]);
  for (const event of events) {
    if ("tool_id" in event && /^读取当前任务(?:[（(]\s*发送前\s*[）)]|\s*发送前)$/.test(event.label?.trim() ?? "")) {
      ids.add(event.tool_id);
    }
  }
  return ids;
}

export function turnBlocks(turn: AssistantConversationTurn, resultEventId?: string,
  inputs: readonly AssistantInputReceipt[] = []): TurnBlock[] {
  const blocks: TurnBlock[] = [];
  const tools = new Map<number, TurnTool>();
  let text = "";
  let textStart = 0;
  let final = false;
  let placedResult = false;

  function flushText() {
    if (text.trim()) blocks.push({kind: "text", key: `text:${textStart}`, text, final});
    text = "";
  }

  const pendingInputs = new Map(inputs.map(item => [item.input_id, item]));
  const preflight = hostPreflightTools(turn.events);
  for (const [index, event] of turn.events.entries()) {
    if ("tool_id" in event && preflight.has(event.tool_id)) continue;
    if (event.type === "assistant_input") {
      const item = pendingInputs.get(event.input_id);
      if (item) {
        flushText();
        blocks.push({kind: "input", key: `input:${item.input_id}`, item});
        pendingInputs.delete(item.input_id);
      }
      continue;
    }
    if ((event.type === "assistant_text" || event.type === "text_delta") && event.final_answer === true && !final) {
      flushText();
      final = true;
    }
    if (event.type === "assistant_text") {
      flushText();
      textStart = index;
      text = event.text;
      continue;
    }
    if (event.type === "unknown" || event.type === "error" || event.type === "agent_end") {
      if (event.type === "unknown" || event.type === "error") {
        flushText();
        blocks.push({kind: "notice", key: `notice:${index}`, state: event.type});
      }
      for (const tool of tools.values()) {
        if (tool.state === "running") tool.state = turn.status === "stopped" ? "cancelled" : "unreturned";
      }
      continue;
    }
    if (event.type === "tool_progress" || event.type === "confirmation_wait") {
      const tool = tools.get(event.tool_id);
      if (!tool || tool.state === "failed" || tool.state === "succeeded") continue;
      if (event.type === "tool_progress") {
        if (tool.state !== "running") continue;
        if (event.progress !== undefined && event.progress >= 0 && event.progress <= 1) tool.progress = event.progress;
        if ("summary" in event && typeof event.summary === "string") tool.summary = event.summary;
      } else {
        tool.state = "waiting";
        tool.summary = event.message;
      }
      continue;
    }
    if (event.type === "text_delta") {
      if (!text) textStart = index;
      text += event.delta;
      continue;
    }
    if (event.type === "business_result" && event.event_id === resultEventId) {
      if (placedResult) continue;
      placedResult = true;
      flushText();
      blocks.push({ kind: "result", key: `result:${event.event_id}` });
      continue;
    }
    if (event.type !== "tool_start" && event.type !== "tool_end") continue;
    let tool = tools.get(event.tool_id);
    if (!tool) {
      flushText();
      tool = {id: event.tool_id, label: event.label,
        state: turn.status === "running" ? "running" : turn.status === "stopped" ? "cancelled" : "unreturned"};
      tools.set(tool.id, tool);
      const previous = blocks.at(-1);
      if (previous?.kind === "tools") previous.tools.push(tool);
      else blocks.push({kind: "tools", key: `tools:${tool.id}`, tools: [tool]});
      if (event.type === "tool_start") {
        tool.target = event.display_target;
        tool.startedAt = event.at;
      }
    }
    if (event.type === "tool_end") {
      tool.label ||= event.label;
      tool.state = event.ok ? "succeeded" : "failed";
      tool.summary = event.summary;
      tool.failure = event.failure;
      tool.target ??= event.display_target;
    }
  }
  flushText();

  // Public text before and between tools is an event-ordered work log. The
  // persisted body is authoritative for the final text after the last tool,
  // but it may contain the whole reply, only its settled suffix, or a rewrite.
  const persisted = turn.assistant_text.trimEnd();
  if (persisted.trim()) {
    let finalIndex = blocks.length - 1;
    while (blocks[finalIndex]?.kind === "result" || blocks[finalIndex]?.kind === "notice") finalIndex -= 1;
    const last = blocks[finalIndex];
    const workText = blocks.slice(0, last?.kind === "text" ? finalIndex : blocks.length)
      .map(block => block.kind === "text" ? block.text : "").join("");
    const final = workText.trim() && persisted.trimStart().startsWith(workText.trimStart())
      ? persisted.trimStart().slice(workText.trimStart().length) : persisted;
    const finalBlock = { kind: "text", key: last?.kind === "text" ? last.key : "text:saved", text: final, final: last?.kind === "text" && last.final } as const;
    if (last?.kind === "text") blocks.splice(finalIndex, 1, ...(final.trim() ? [finalBlock] : []));
    else if (final.trim()) blocks.push(finalBlock);
  }
  // Some old histories only returned the receipt on a later turn.
  for (const item of pendingInputs.values()) blocks.push({kind: "input", key: `input:${item.input_id}`, item});
  return blocks;
}

export type TurnReadingState = {
  get: (key: string, fallback: boolean) => boolean;
  save: (key: string, open: boolean) => void;
};

export function hasPrivateExecutionText(text: string) {
  return /\b(?:authorization|api[_ -]?key|(?:access|refresh)[_ -]?token|password|(?:private[_ -]?)?reasoning(?:[_ -]?(?:content|text))?|thinking)\b["']?\s*[:=]|\bbearer\s+[a-z0-9._~-]{8,}|\bsk-(?:proj-)?[a-z0-9_-]{12,}|-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----/i.test(text);
}

// Only user-facing tool receipts reach this surface. Older events can still
// carry transport errors or raw tool responses in a summary.
export function publicExecutionText(value?: string | null) {
  const text = value?.trim();
  return text && !hasPrivateExecutionText(text)
    && !/(?:https?:\/\/|file:\/\/|Traceback|ECONNREFUSED|ENOTFOUND|\/(?:Users|Volumes|private|tmp|home|var)\/|[a-z]:\\|^[{[])/i.test(text) ? text : null;
}

export function isLocalAssistantTurn(turn: AssistantConversationTurn) {
  const response = turn.result?.response;
  return turn.result?.kind === "task_turn" && response !== null && typeof response === "object"
    && "provider" in response && response.provider === "local";
}

function ElapsedTime({ at }: { at?: string }) {
  const start = at ? Date.parse(at) : NaN;
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (!Number.isFinite(start)) return;
    const tick = () => setNow(Date.now());
    tick();
    const timer = window.setInterval(tick, 1000);
    return () => window.clearInterval(timer);
  }, [start]);
  const seconds = Math.max(0, Math.floor((now - start) / 1000));
  if (!Number.isFinite(seconds)) return null;
  const minutes = Math.floor(seconds / 60);
  return <span className="assistant-activity-time" aria-hidden="true">{minutes ? `${minutes} 分 ` : ""}{seconds % 60} 秒</span>;
}

function eventTime(event: AssistantConversationTurn["events"][number] | undefined) {
  return event && "at" in event && typeof event.at === "string" ? event.at : undefined;
}

export function TurnActivity({ turn, tools, trajectory }: { turn: AssistantConversationTurn; tools: TurnTool[]; trajectory?: AgentRunTrajectory | null }) {
  const running = turn.status === "running";
  const openWait = [...tools].reverse().find(tool => tool.state === "waiting");
  if (!running && !(turn.status === "completed" && !turn.result && openWait)) return null;
  const preflight = hostPreflightTools(turn.events);
  const recent = [...turn.events].reverse().find(event => {
    if ("tool_id" in event && preflight.has(event.tool_id)) return false;
    return event.type === "confirmation_wait" || event.type === "unknown" || event.type === "error" || event.type === "agent_end"
      || event.type === "tool_end" || event.type === "tool_start" || event.type === "text_delta" || event.type === "assistant_text";
  });
  const active = tools.filter(tool => tool.state === "running");
  const current = active.at(-1);
  const waiting = !current && openWait;
  if (!current && !waiting && recent && ["unknown", "error", "agent_end"].includes(recent.type)) return null;
  if (!current && !waiting && turn.events.some(event =>
    event.type === "text_delta" && event.final_answer === true && event.delta.trim()
    || event.type === "assistant_text" && event.final_answer === true && event.text.trim())) return null;
  const status = trajectory ? publicAgentRunStatus(trajectory) : null;
  const progress = current?.progress === undefined ? status?.progress : Math.round(current.progress * 100);
  const note = receiptText(current ? current.summary : openWait?.summary);
  const started = eventTime(turn.events.find(event => event.type === "agent_start"));
  return <p className="assistant-stream-status" role="status">
    {!waiting ? <LoaderCircle aria-hidden size={14} className="is-spinning"/> : null}
    <span>{current ? <ToolName tool={current} running/> : waiting ? "等待确认" : status?.label ?? "正在处理…"}
      {active.length > 1 ? <span> · 另 {active.length - 1} 项</span> : null}</span>
    {note ? <span>{note}</span> : null}
    {!waiting && progress != null ? <span role="progressbar" aria-label={current ? toolLabel(current) : "处理进度"} aria-valuenow={progress}>{progress}%</span> : null}
    {!waiting ? <ElapsedTime at={started ?? current?.startedAt ?? (recent?.type === "tool_end" ? recent.at : undefined)}/> : null}
  </p>;
}

// Old conversations contain the label that was stored at execution time. This
// compatibility map is read-only; the original events stay intact for diagnostics.
const historicalToolLabels = new Map<string, string>([
  ["导入固定资源音频", "导入所选音频"],
  ["回查资源音频原请求", "核对上次音频导入"],
  ["回查资源采用与撤销来源", "查看音频使用记录"],
  ["回查资源音频导入", "查看音频导入结果"],
  ["查询原故事板重算", "查看上次分镜修改"],
  ["读取剪辑资源目录", "查看剪辑资源"],
  ["读取 Agent 运行追踪", "查看制作记录"],
  ["读取动画源码", "查看动画模板"],
  ["按证据选片建作品", "用选中的片段创建作品"],
  ["检索原片选段证据", "查找原片片段"],
  ["核对原片任务", "查看原片作品"],
  ["采用真实主题", "采用选题"],
  ["读取本段固定依据", "查看本段出处"],
  ["查询原撤销重做请求", "核对上次撤销或重做"],
  ["读取当前任务", "查看当前作品"],
  ["读取任务工作目录", "查看作品文件"],
  ["读取工作文件", "读取作品文件"],
  ["写入工作文件", "保存作品文件"],
  ["修改工作文件", "修改作品文件"],
  ["执行任务程序", "处理作品文件"],
  ["回读原程序执行", "查看文件处理结果"],
  ["停止原程序执行", "停止处理文件"],
  ["登记工作产物", "保存作品成果"],
  ["准备类型化修改预览", "准备剪辑预览"],
  ["读取真实编辑能力", "查看可用的剪辑操作"],
  ["按版本读取文案段落窗口", "查看文案段落"],
  ["创建文案首窗草稿", "保存文案开头"],
  ["修改或追加文案窗口", "修改或续写文案"],
  ["核查并采用完整已存稿", "检查并采用完整文案"],
  ["查询原文案窗口请求", "核对上次文案修改"],
  ["读取任务对象细节", "查看作品内容"],
  ["核对回执", "核对结果"],
  ["读取预览作业结果", "查看预览结果"],
  ["读取任务媒体作业", "查看素材处理进度"],
  ["读取原成片质检", "查看成片检查结果"],
  ["查询原质检续作回执", "查看上次成片检查"],
  ["接续原失败质检阶段", "继续检查成片"],
  ["读取实际结果检查", "查看检查结果"],
  ["检查实际输出", "检查成片"],
  ["查询原观察请求", "核对上次检查"],
  ["回读编辑请求结果", "核对上次剪辑修改"],
  ["查看图片程序能力", "查看图片制作选项"],
  ["回读原图片程序请求", "核对上次图片制作"],
  ["查看可复用工具能力", "查看可用的图片工具"],
  ["查看工具版本与参数", "查看图片工具的用法"],
  ["查询工具保存结果", "查看图片工具是否已保存"],
  ["用工具准备图片来源", "用已有工具制作图片"],
  ["编排受控业务工具", "整理剪辑操作"],
  ["提交连续制作", "开始导出视频"],
  ["开始连续制作", "开始导出视频"],
  ["继续连续制作", "继续导出视频"],
  ["取消连续制作", "取消导出视频"],
  ["读取原制作作业", "查看导出进度"],
  ["读取执行单元能力与预算来源", "查看制作条件"],
  ["提交有界设备能力准备", "准备这台电脑"],
  ["查询原设备准备请求", "查看设备准备进度"],
  ["核验并发布原设备准备结果", "检查设备准备"],
  ["读取原段落画面候选", "查看本段可用画面"],
  ["读取选中引用", "查看所选引用"],
  ["读取素材治理状态", "查看素材使用状态"],
  ["读取候选证据包", "查看候选素材出处"],
  ["跨库查找创作候选", "查找相关素材和资料"],
  ["回读固定创作候选", "查看所选素材或资料"],
  ["检索可见素材", "搜索素材库"],
  ["读取素材时间证据", "查看素材片段和时间"],
  ["读取 Skill", "查看创作方法"],
  ["运行命令", "处理作品文件"],
  ["执行命令", "处理作品文件"],
  ["已运行命令", "处理作品文件"],
  ["运行任务程序", "处理作品文件"],
  ["工具调用", "处理请求"],
  ["助手操作", "处理请求"],
]);

export function isExportActivity(label: string) {
  const action = historicalToolLabels.get(label) ?? label;
  return action === "开始导出视频" || action === "继续导出视频";
}

const technicalActivityText = /(?:Agent|Skill|[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]+|[a-z0-9][a-z0-9-]{24,}|[{}<>]|(?:HTTP|JSON|Traceback|localhost)|工具(?:调用|参数|已返回)|[回读]读原|回读|回执|契约|状态机|执行单元|执行上下文|标定|作业|预检|源码|(?:^|[\s：:])(?:ffmpeg|ffprobe|bash|sudo|python3?|node|curl)(?:$|[\s：:]))/i;

function diagnosticToolLabel(value?: string | null) {
  const label = publicExecutionText(value);
  return label && !/^(?:bash|sh|zsh|pwsh|powershell|cmd|exec(?:_command)?|shell|terminal|read_file|command)(?:$|[\s:])/i.test(label)
    && !/^[a-z][a-z0-9]*(?:_[a-z0-9]+)+$/i.test(label) ? label : null;
}

function toolLabel(tool: TurnTool) {
  const label = tool.label.trim();
  return historicalToolLabels.get(label) ?? (
    /^(?:正在)?(?:查看|查询|核对|检查|读取|复查|核查|查找|检索|搜索|预览|准备|生成|重新生成|保存|修改|调整|新增|添加|导入|采用|确认|取消|撤销|重做|继续|停止|开始|记录|恢复|选择|更换|用|从|更新|整理|读取|修订|另存|停用|建议|处理)[\p{Script=Han}、和与]{1,24}$/u.test(label)
    && !technicalActivityText.test(label) ? label : "处理请求"
  );
}

function toolIcon(tool: TurnTool) {
  const label = toolLabel(tool);
  if (/声音|旁白|配音|音轨|音效|配乐/.test(label)) return AudioLines;
  if (/文案|字幕|文件|稿|资料/.test(label)) return FileText;
  if (/素材|图像|图片|模板/.test(label)) return Images;
  if (/时间线|镜头|剪辑|画幅|修改|成片|导出/.test(label)) return Clapperboard;
  return Activity;
}

function ToolIcon({ tools }: { tools: TurnTool[] }) {
  const first = toolIcon(tools[0]);
  const Icon = tools.every(tool => toolIcon(tool) === first) ? first : Layers2;
  return <Icon className="assistant-activity-icon" aria-hidden size={14}/>;
}

function receiptText(value?: string) {
  const text = publicExecutionText(value);
  return text && !technicalActivityText.test(text) && !/[\w-]{24,}|[\/\\]|\b[A-Z]{2,}\d+\b/.test(text) ? text : null;
}

const toolTargets = new Set(["当前工作区", "当前作品", "视频模板库", "剪辑资源库", "素材库", "所选素材", "当前镜头", "作品段落", "文案段落", "声音库"]);

function ToolName({ tool, running = false, showTarget = false }: { tool: TurnTool; running?: boolean; showTarget?: boolean }) {
  const label = toolLabel(tool);
  const name = running && !label.startsWith("正在") ? `正在${label}` : label;
  const target = showTarget && tool.target && toolTargets.has(tool.target) ? tool.target : null;
  return <span className="assistant-activity-name">{name}{target && label !== target
    ? <span className="assistant-activity-target"> · {target}</span> : null}</span>;
}

function stepNote(tool: TurnTool, reply: string) {
  let note;
  if (tool.state === "failed") {
    const effect = tool.failure?.submission_effect;
    note = effect === "not_submitted" ? "这一步没有开始。" : effect === "rejected" ? "这一步未获允许。"
      : effect === "unknown" ? "还不能确认这一步的结果。" : "这一步没完成。";
  } else if (tool.state === "unreturned") note = "还不能确认这一步的结果。";
  else if (tool.state === "cancelled") note = "这一步已停止。";
  else note = receiptText(tool.summary);
  return note && !reply.includes(note) ? note : null;
}

export function TurnToolActivity({ tools, turn, reading, surfacedElsewhere = "", expanded = false, group }: {
  expanded?: boolean; group?: string;
  tools: TurnTool[]; turn: AssistantConversationTurn; reading?: TurnReadingState; surfacedElsewhere?: string;
}) {
  const running = turn.status === "running";
  const visible = running ? tools.filter(tool => tool.state !== "running") : tools;
  const readingKey = `${turn.id}:process` + (group ?? "");
  const [manualOpen, setManualOpen] = useState<boolean>();
  const open = manualOpen ?? reading?.get(readingKey, expanded) ?? expanded;
  if (!visible.length) return null;
  const start = Date.parse(eventTime(turn.events.find(event => event.type === "agent_start")) ?? "");
  const end = Date.parse(eventTime([...turn.events].reverse().find(event => event.type === "agent_end")) ?? "");
  const completed = visible.filter(tool => tool.state === "succeeded").length;
  const label = running ? completed === visible.length ? `已完成 ${completed} 项步骤` : "查看已处理步骤"
    : end >= start ? `用时 ${Math.floor((end - start) / 1000)} 秒` : "查看过程";
  return <details className="assistant-inline-activity assistant-inline-completed" aria-label="本轮操作"
    data-reading-key={readingKey} open={open} onToggle={event => {
      if (event.target !== event.currentTarget || event.currentTarget.open === open) return;
      setManualOpen(event.currentTarget.open);
      reading?.save(readingKey, event.currentTarget.open);
    }}>
    <summary><span>{label}</span><ChevronRight className="assistant-activity-chevron" aria-hidden size={14}/></summary>
    <ol className="assistant-inline-receipts" aria-label="操作回执">{visible.map(tool => {
      const note = stepNote(tool, surfacedElsewhere);
      return <li key={tool.id}>
        <div className="assistant-activity-row"><ToolIcon tools={[tool]}/><ToolName tool={tool} showTarget/>
          {tool.state === "waiting" ? <span className="assistant-activity-state">等待确认</span> : null}</div>
        {note ? <p>{note}</p> : null}
      </li>;
    })}</ol>
  </details>;
}

const usageSources: Record<string, string> = { provider: "供应商实测", local_estimate: "本地估算", compaction: "仅上下文压缩记录" };
const eventLabels: Record<string, string> = {
  turn_start: "开始一轮回复", turn_end: "结束一轮回复", agent_start: "开始执行", agent_end: "结束执行",
  agent_settled: "运行已收尾", tool_start: "开始工具调用", tool_end: "工具调用返回", nested_tool: "业务工具返回",
  business_result: "收到业务回执", retry: "内部重试", context_compaction: "上下文压缩",
  queue_update: "追加要求队列更新",
  compaction_start: "开始上下文压缩", compaction_end: "结束上下文压缩",
};
const statusLabels: Record<string, string> = {
  started: "已开始", running: "进行中", succeeded: "已完成", completed: "已完成", failed: "未完成",
  cancelled: "已取消", rejected: "已拒绝", stopped: "已停止", unknown: "待核实",
};
const failureLabels: Record<string, string> = {
  business_tool_failed: "业务工具失败", tool_failed: "工具调用失败", provider_error: "模型服务失败", timeout: "运行超时",
};
const formatNumber = new Intl.NumberFormat("zh-CN");
const formatTime = new Intl.DateTimeFormat("zh-CN", { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
const formatPreciseTime = new Intl.DateTimeFormat("zh-CN", {
  hour: "2-digit", minute: "2-digit", second: "2-digit", fractionalSecondDigits: 3, hour12: false,
});
const elapsed = (ms?: number | null, showMilliseconds = false) => typeof ms !== "number" || !Number.isFinite(ms) || ms < 0 ? null
  : ms < 1000 ? `${formatNumber.format(ms)} 毫秒` : `${formatNumber.format(showMilliseconds ? ms / 1000 : Math.round(ms / 10) / 100)} 秒`;

function TimingPoint({ milliseconds }: { milliseconds: number }) {
  const date = new Date(milliseconds);
  return Number.isFinite(date.getTime())
    ? <time dateTime={date.toISOString()} title={date.toISOString()}>{formatPreciseTime.format(date)}</time>
    : "未知";
}

type ToolTiming = {
  key: string;
  start?: AssistantTraceEvent;
  end?: AssistantTraceEvent;
  conflict?: boolean;
};

function toolTimings(events: AssistantTraceEvent[]): ToolTiming[] {
  const rows: ToolTiming[] = [];
  const startsById = new Map<string, ToolTiming>();
  const openByCall = new Map<string, ToolTiming>();
  for (const [index, event] of events.entries()) {
    if (event.type === "tool_start") {
      const row = { key: event.event_id ?? `start:${index}`, start: event };
      rows.push(row);
      if (event.event_id) startsById.set(event.event_id, row);
      if (event.tool_call_ref) openByCall.set(event.tool_call_ref, row);
    } else if (event.type === "tool_end") {
      const parent = event.parent_event_id ? startsById.get(event.parent_event_id) : undefined;
      const row = parent ?? (event.tool_call_ref ? openByCall.get(event.tool_call_ref) : undefined);
      const ref = row?.start?.tool_call_ref;
      const conflict = Boolean(ref && event.tool_call_ref && ref !== event.tool_call_ref);
      if (row && !row.end && !conflict) {
        row.end = event;
        if (ref && openByCall.get(ref) === row) openByCall.delete(ref);
      } else {
        rows.push({ key: event.event_id ?? `end:${index}`, end: event, conflict });
      }
    }
  }
  return rows;
}

function elapsedToolTime(tool: ToolTiming, started: number, ended: number) {
  // The trace does not distinguish measured durations from clock-derived values.
  if (!tool.start || !tool.end || tool.conflict
    || Number.isFinite(started) && Number.isFinite(ended) && ended < started) return null;
  return elapsed(tool.end.duration_ms);
}

const mediaPhaseLabels: Record<string, string> = {
  segment_video: "片段画面", segment_revision: "片段声音", audio_assembly: "音频组装", audio_delivery: "音频交付",
  picture_packet_copy: "画面封装", picture_fragment: "画面渲染", subtitle_sidecar: "字幕生成", final_mux: "成片封装",
};

function JobTiming({ job }: { job: OriginalProductionJob }) {
  const { workspaceId, taskId, jobId } = job;
  const [result, setResult] = useState<TaskJobTiming | "error" | null>(null);
  const [retry, setRetry] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    void getTaskJobTiming(taskId, jobId, controller.signal).then(value => {
      if (controller.signal.aborted) return;
      if (value.workspace_id !== workspaceId || value.task_id !== taskId || value.job_id !== jobId) {
        setResult("error");
        return;
      }
      setResult(value);
    }).catch(() => {
      if (!controller.signal.aborted) setResult("error");
    });
    return () => controller.abort();
  }, [workspaceId, taskId, jobId, retry]);

  if (result === null) return <p role="status">正在读取原作业阶段耗时…</p>;
  const record = result === "error" ? null : result;
  const queue = record?.device_queue_windows;
  return <>
    {queue?.length ? <>
      <p>设备排队耗时按各次入队到获得许可的时间显示。</p>
      <ol className="assistant-trace-events" aria-label="设备排队耗时">
        {queue.map(window => <li key={JSON.stringify([window.request_id, window.epoch, window.permit_generation])}>
          <span>{(window.phase && mediaPhaseLabels[window.phase]) ?? "设备单元"}</span>
          <small>设备请求 <code>{window.request_id}</code></small>
          <small>尝试 {window.attempt_number ?? "未知"} · 入队轮次 {window.epoch ?? "未知"} · 许可代次 {window.permit_generation ?? "未知"}</small>
          <small>入队 <TimingPoint milliseconds={Date.parse(window.queued_at ?? "")}/> · 获得许可 <TimingPoint milliseconds={Date.parse(window.granted_at ?? "")}/></small>
          <small>排队耗时 {elapsed(window.duration_ms, true) ?? "未知"}</small>
        </li>)}
      </ol>
    </> : <p>设备排队耗时：{elapsed(record?.device_queue_ms) ?? "未知"}。{record && record.device_queue_ms == null
      ? "缺少同次排队和获许可的时间记录。" : null}</p>}
    {record?.media_units.length ? <>
      <p>媒体执行耗时按各次执行的开始与结算记录显示。</p>
      <ol className="assistant-trace-events" aria-label="媒体执行耗时">
        {record.media_units.map((unit, index) => <li key={index}>
          <span>{mediaPhaseLabels[unit.phase] ?? "媒体单元"} · 执行记录 {index + 1}</span>
          <small>开始 <TimingPoint milliseconds={Date.parse(unit.started_at ?? "")}/> · 结算 <TimingPoint milliseconds={Date.parse(unit.settled_at ?? "")}/></small>
          <small>执行耗时 {elapsed(unit.duration_ms) ?? "未知"}</small>
        </li>)}
      </ol>
    </> : <p>媒体执行耗时：未知。{record ? "缺少可核对的媒体执行记录。" : null}</p>}
    {result === "error" ? <div role="alert">暂时无法读取这次作业的阶段记录。<Button variant="ghost" type="button"
      onClick={() => { setResult(null); setRetry(value => value + 1); }}>重读阶段记录</Button></div> : null}
  </>;
}

function TurnTiming({ trace, hasPublicTools, originalJob, localExecution }: {
  trace: AssistantTurnTrace; hasPublicTools: boolean; originalJob: OriginalProductionJob | null; localExecution: boolean;
}) {
  const attempts = trace.model_attempts ?? [];
  const tools = toolTimings(trace.events);
  const hasJob = trace.associations?.some(item => item.kind === "job");
  const localDuration = localExecution ? elapsed(trace.duration_ms) : null;
  if (localExecution && !localDuration && !tools.length && !originalJob && !hasJob) return null;
  return <section aria-label="阶段耗时">
    <h3>阶段耗时</h3>
    {localDuration ? <p>整轮耗时 {localDuration}</p> : null}
    {!localExecution && (attempts.length ? <>
      <p>首段文字等待从每次模型请求发出算到收到首段文字。</p>
      <ol className="assistant-trace-events" aria-label="模型请求耗时">
        {attempts.map((attempt, index) => {
          const firstText = attempt.first_text_ms;
          const duration = attempt.latency_ms;
          const firstWait = firstText != null && duration != null && firstText > duration ? null : elapsed(firstText);
          return <li key={attempt.id}>
            <span>模型请求 {index + 1} · {attempt.status === "interrupted" ? "已中断" : statusLabels[attempt.status] ?? "未知"}</span>
            <small>请求开始 <TimingPoint milliseconds={attempt.started_at_ms ?? NaN}/></small>
            <small>首段文字等待 {firstWait ?? "未知"}</small>
            <small>请求总耗时 {elapsed(duration) ?? "未知"}</small>
          </li>;
        })}
      </ol>
    </> : <p>模型首段文字等待：未知（没有模型请求计时记录）。</p>)}
    {tools.length ? <ol className="assistant-trace-events" aria-label="工具执行耗时">
      {tools.map((tool, index) => {
        const { key, start, end } = tool;
        const title = start && end ? "工具调用" : start ? eventLabels.tool_start : eventLabels.tool_end;
        const started = Date.parse(start?.at ?? "");
        const ended = Date.parse(end?.at ?? "");
        const duration = elapsedToolTime(tool, started, ended);
        const hasTiming = duration !== null || Number.isFinite(started) || Number.isFinite(ended);
        const label = hasTiming || !hasPublicTools ? diagnosticToolLabel(start?.label) ?? diagnosticToolLabel(end?.label) : null;
        const status = end?.status ?? (end?.ok === true ? "succeeded" : end?.ok === false ? "failed" : null);
        return <li key={key}>
          <span>{label ? `${title}：${label}` : `${title} ${index + 1}`}{status ? ` · ${statusLabels[status] ?? "未知"}` : null}</span>
          <small>开始 <TimingPoint milliseconds={started}/> · 返回 <TimingPoint milliseconds={ended}/></small>
          <small>执行耗时 {duration ?? "未知"}</small>
        </li>;
      })}
    </ol> : !localExecution ? <p>工具执行耗时：未知（没有工具计时记录）。</p> : null}
    {originalJob ? <JobTiming key={JSON.stringify([originalJob.workspaceId, originalJob.taskId, originalJob.jobId])} job={originalJob}/>
      : hasJob ? <p>设备排队耗时：未知。媒体执行耗时：未知。缺少可核对的原作业阶段记录。</p> : null}
  </section>;
}

function TraceEvent({ event }: { event: AssistantTraceEvent }) {
  const time = event.at ? Date.parse(event.at) : NaN;
  const label = publicExecutionText(event.label);
  const failure = event.failure_class ? failureLabels[event.failure_class] ?? "有失败记录" : null;
  return <li>
    <span>{eventLabels[event.type] ?? "记录事件"}{label ? `：${label}` : ""}</span>
    <small>{[Number.isFinite(time) && formatTime.format(time), event.status && statusLabels[event.status],
      event.ok === false && "未完成", event.ok === true && "已返回", elapsed(event.duration_ms), failure].filter(Boolean).join("，")}</small>
  </li>;
}

function TurnUsage({ trace, model }: { trace: AssistantTurnTrace; model: string | null }) {
  const usage = trace.usage_status === "unknown" ? null : trace.provider_usage;
  const details = trace.usage_status === "unknown" ? null : trace.usage_details;
  const shownModel = details?.model ?? trace.model ?? model;
  const modelLatency = details?.latency_ms ?? trace.latency_ms ?? null;
  const cost = details?.estimated_cost ?? trace.estimated_cost ?? null;
  const source = trace.usage_source ? usageSources[trace.usage_source] : null;
  const counts = usage ? ([
    ["总计", usage.totalTokens], ["输入", usage.input], ["输出", usage.output],
    ["缓存读取", usage.cacheRead], ["缓存写入", usage.cacheWrite],
  ] as const).filter((entry): entry is readonly [typeof entry[0], number] => entry[1] != null) : [];
  return <dl className="assistant-trace-usage" aria-label="本轮用量">
    {shownModel ? <div><dt>模型</dt><dd>{shownModel}</dd></div> : null}
    <div><dt>用量来源</dt><dd>{trace.usage_status === "unknown" ? "未提供" : source ?? (trace.usage_status === "estimated" ? "估算，来源未注明" : "来源未注明")}</dd></div>
    {counts.length ? <div><dt>Token</dt><dd>{counts.map(([label, value]) => <span key={label}>{label} {formatNumber.format(value)}</span>)}</dd></div> : null}
    <div><dt>模型耗时</dt><dd>{elapsed(modelLatency) ?? "未提供"}</dd></div>
    <div><dt>整轮耗时</dt><dd>{elapsed(trace.duration_ms) ?? "未提供"}</dd></div>
    <div><dt>费用</dt><dd>{cost && cost.status === "estimated" && Number.isFinite(cost.amount)
      ? `${cost.amount} ${cost.currency}（估算）` : "未提供"}</dd></div>
  </dl>;
}

export function AssistantTurnDiagnostics({ turn, hasPublicTools, model, conversationId, originalJob }: {
  turn: AssistantConversationTurn; hasPublicTools: boolean; model: string | null; conversationId: string;
  originalJob: OriginalProductionJob | null;
}) {
  const [trace, setTrace] = useState<AssistantTurnTrace | null>(null);
  const [error, setError] = useState(false);
  const [retry, setRetry] = useState(0);
  const [earlier, setEarlier] = useState<"idle" | "loading" | "error">("idle");
  const loaded = useRef(false);
  const running = turn.status === "running";
  useEffect(() => {
    if (running || loaded.current) return;
    let active = true;
    setError(false);
    void getAssistantTurnTrace(turn.id).then(value => {
      if (value.turn_id !== turn.id || value.conversation_id !== conversationId) throw new Error("Unexpected turn trace");
      if (active) { loaded.current = true; setTrace(value); }
    }).catch(() => { if (active) setError(true); });
    return () => { active = false; };
  }, [retry, running, turn.id, conversationId]);

  async function loadEarlier(before: number) {
    if (earlier === "loading") return;
    setEarlier("loading");
    try {
      const value = await getAssistantTurnTrace(turn.id, before);
      if (value.turn_id !== turn.id || value.conversation_id !== conversationId) throw new Error("Unexpected turn trace");
      setTrace(current => current ? { ...value, events: [...value.events, ...current.events] } : value);
      setEarlier("idle");
    } catch { setEarlier("error"); }
  }

  const businessEventIds = new Set<string>();
  const events = trace?.events.filter(event => {
    if (event.type === "business_result" && event.event_id) {
      if (businessEventIds.has(event.event_id)) return false;
      businessEventIds.add(event.event_id);
    }
    return Object.hasOwn(eventLabels, event.type) && event.type !== "tool_start" && event.type !== "tool_end"
      && (!hasPublicTools || event.type !== "nested_tool");
  }) ?? [];
  const localExecution = isLocalAssistantTurn(turn) && !trace?.model_attempts?.length && !trace?.provider_usage;
  return <section className="assistant-trace" aria-label="轮次诊断详情"><div className="assistant-trace-body">
      {running ? <p>{localExecution ? "本轮结束后可查看执行详情。" : "本轮结束后可查看用量和技术详情。"}</p>
        : error ? <div role="alert"><p>执行记录暂时无法读取。</p><Button variant="ghost" type="button" onClick={() => setRetry(value => value + 1)}>重试读取记录</Button></div>
          : trace ? <>
            {localExecution ? <p>本轮未调用模型。</p> : <TurnUsage trace={trace} model={model}/>}
            <TurnTiming trace={trace} hasPublicTools={hasPublicTools} originalJob={originalJob} localExecution={localExecution}/>
            {trace.failure_class ? <p>运行记录包含{failureLabels[trace.failure_class] ?? "一次失败"}。</p> : null}
            {trace.retry_count ? <p>内部重试 {trace.retry_count} 次</p> : null}
            {events.length ? <ol className="assistant-trace-events" aria-label="技术事件">
              {events.map((event, index) => <TraceEvent key={event.event_id ?? `${event.type}:${event.step ?? index}`} event={event}/>)}
            </ol> : null}
            {earlier === "error" ? <p role="alert">较早的记录暂时无法读取。</p> : null}
            {trace.next_before != null ? <Button variant="ghost" type="button" disabled={earlier === "loading"} onClick={() => void loadEarlier(trace.next_before!)}>{earlier === "loading" ? "正在读取…" : "加载更早记录"}</Button> : null}
          </> : <p role="status">正在读取执行记录…</p>}
    </div></section>;
}
