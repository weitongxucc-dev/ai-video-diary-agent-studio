"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import { Activity, AudioLines, ChevronRight, CircleAlert, Clapperboard, FileText, Images, Layers2, LoaderCircle, SquareTerminal } from "lucide-react";
import { getAssistantTurnTrace } from "@/lib/api";
import { getTaskJobTiming, type TaskJobTiming } from "@/lib/api/creation-tasks";
import type { AssistantConversationTurn, AssistantToolFailure } from "@/lib/types";
import type { AssistantTraceEvent, AssistantTurnTrace } from "@/lib/types/assistant";
import type { OriginalProductionJob } from "./creation-task/assistant-result-location";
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
  | { kind: "text"; key: string; text: string }
  | { kind: "tools"; key: string; tools: TurnTool[] }
  | { kind: "result"; key: string }
  | { kind: "notice"; key: string; state: "unknown" | "error"; message: string };

export function turnBlocks(turn: AssistantConversationTurn, resultEventId?: string): TurnBlock[] {
  const blocks: TurnBlock[] = [];
  const tools = new Map<number, TurnTool>();
  let text = "";
  let textStart = 0;
  let placedResult = false;

  function flushText() {
    if (text.trim()) blocks.push({kind: "text", key: `text:${textStart}`, text});
    text = "";
  }

  for (const [index, event] of turn.events.entries()) {
    if (event.type === "assistant_text") {
      flushText();
      textStart = index;
      text = event.text;
      continue;
    }
    if (event.type === "unknown" || event.type === "error" || event.type === "agent_end") {
      if (event.type === "unknown" || event.type === "error") {
        flushText();
        blocks.push({kind: "notice", key: `notice:${index}`, state: event.type, message: event.message});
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
  if (!persisted.trim()) return blocks;
  let finalIndex = blocks.length - 1;
  while (blocks[finalIndex]?.kind === "result" || blocks[finalIndex]?.kind === "notice") finalIndex -= 1;
  const last = blocks[finalIndex];
  const workText = blocks.slice(0, last?.kind === "text" ? finalIndex : blocks.length)
    .map(block => block.kind === "text" ? block.text : "").join("");
  const final = workText.trim() && persisted.trimStart().startsWith(workText.trimStart())
    ? persisted.trimStart().slice(workText.trimStart().length) : persisted;
  const finalBlock = { kind: "text", key: last?.kind === "text" ? last.key : "text:saved", text: final } as const;
  if (last?.kind === "text") blocks.splice(finalIndex, 1, ...(final.trim() ? [finalBlock] : []));
  else if (final.trim()) blocks.push(finalBlock);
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

export function TurnActivity({ turn, continuation }: { turn: AssistantConversationTurn; continuation?: boolean }) {
  if (turn.status !== "running") return null;
  let recent: AssistantConversationTurn["events"][number] | undefined;
  for (let index = turn.events.length - 1; index >= 0; index--) {
    const event = turn.events[index];
    if (event.type === "tool_end" || event.type === "text_delta" && event.delta.trim()
      || event.type === "assistant_text" || event.type === "confirmation_wait"
      || event.type === "unknown" || event.type === "error" || event.type === "agent_end") {
      recent = event;
      break;
    }
  }
  if (recent && recent.type !== "tool_end" || !recent && turn.assistant_text.trim()) return null;
  const activity = continuation && !recent ? "继续完成原要求" : "正在处理";
  return <p className="assistant-stream-status">
    <LoaderCircle aria-hidden size={14} className="is-spinning"/>
    <span role="status">{activity}</span><ElapsedTime at={recent?.type === "tool_end" ? recent.at : turn.created_at}/>
  </p>;
}

function publicToolLabel(value?: string | null) {
  const label = publicExecutionText(value);
  return label && !/^(?:bash|sh|zsh|pwsh|powershell|cmd|exec(?:_command)?|shell|terminal|read_file|command)(?:$|[\s:])/i.test(label)
    && !/^[a-z][a-z0-9]*(?:_[a-z0-9]+)+$/i.test(label) ? label : null;
}

function toolLabel(tool: TurnTool) {
  return publicToolLabel(tool.label) ?? "处理请求";
}

function completedToolSummary(tools: TurnTool[]) {
  const counts = new Map<string, number>();
  for (const tool of tools) {
    const label = toolLabel(tool);
    counts.set(label, (counts.get(label) ?? 0) + 1);
  }
  const representatives = [...counts].slice(0, 2);
  const remaining = tools.length - representatives.reduce((sum, [, count]) => sum + count, 0);
  const labels = representatives.map(([label, count]) => count > 1 ? `${label} ×${count}` : label);
  if (remaining) labels.push(`另 ${remaining} 项`);
  return labels.join(" · ");
}

function toolIcon(tool: TurnTool) {
  const label = tool.label;
  if (/^(?:运行命令|执行命令|已运行命令|执行任务程序|运行任务程序)(?:$|[：:\s])/.test(label)) return SquareTerminal;
  if (/声音|旁白|配音|音轨|音效|配乐/.test(label)) return AudioLines;
  if (/文案|字幕|文件|稿|资料/.test(label)) return FileText;
  if (/素材|图像|图片|模板/.test(label)) return Images;
  if (/时间线|镜头|剪辑|画幅|修改/.test(label)) return Clapperboard;
  return Activity;
}

function ToolIcon({ tools }: { tools: TurnTool[] }) {
  const first = toolIcon(tools[0]);
  const Icon = tools.every(tool => toolIcon(tool) === first) ? first : Layers2;
  return <Icon className="assistant-activity-icon" aria-hidden size={14}/>;
}

function receiptText(text?: string) {
  const summary = publicExecutionText(text);
  return summary && !/^工具已返回[，,。]?\s*(?:请查看对应操作回执[。.]?)?$/.test(summary) ? summary : null;
}

function ToolName({ tool, running = false }: { tool: TurnTool; running?: boolean }) {
  const label = toolLabel(tool);
  const activeLabel = label === "工具调用" ? "执行" : label;
  const name = running && !activeLabel.startsWith("正在") ? `正在${activeLabel}` : label;
  const target = publicExecutionText(tool.target);
  const filename = target && /^[\p{Script=Latin}\d_.-]+\.[a-z0-9]{1,8}$/iu.test(target);
  const program = target && toolIcon(tool) === SquareTerminal && /^[a-z][\w.-]*$/i.test(target);
  return <span className="assistant-activity-name" title={name}>{name}{target && label !== target
    ? <span className={`assistant-activity-target${filename ? " is-filename" : program ? " is-program" : ""}`} title={target}> · {target}</span> : null}</span>;
}

function CompletedToolReceipt({ tool, summary, readingKey, reading }: {
  tool: TurnTool; summary: string | null; readingKey: string; reading?: TurnReadingState;
}) {
  const [open, setOpen] = useState(() => reading?.get(readingKey, false) ?? false);
  const label = <><ToolIcon tools={[tool]}/><ToolName tool={tool}/></>;
  if (!summary) return <div className="assistant-activity-row">{label}</div>;
  return <details className="assistant-item-receipt" data-reading-key={readingKey} open={open} onToggle={event => {
    if (event.target !== event.currentTarget) return;
    const next = event.currentTarget.open;
    if (next === open) return;
    setOpen(next);
    reading?.save(readingKey, next);
  }}>
    <summary className="assistant-activity-row">{label}<span className="assistant-activity-state">回执</span></summary>
    <p>{summary}</p>
  </details>;
}

function CompletedTools({ tools, turnId, anchorId, reading, reply }: {
  tools: TurnTool[]; turnId: string; anchorId: number; reading?: TurnReadingState; reply: string;
}) {
  function readingKey(tool: TurnTool) { return `${turnId}:tool:${tool.id}`; }
  const [manualOpen, setManualOpen] = useState<boolean>();
  const expanded = manualOpen ?? tools.some(tool => reading?.get(readingKey(tool), false));
  const single = tools.length === 1 ? tools[0] : null;
  const singleReceipt = single && receiptText(single.summary);
  if (single && (!singleReceipt || reply.includes(singleReceipt))) return <div className="assistant-activity-row">
    <ToolIcon tools={tools}/><ToolName tool={single}/>
  </div>;
  return <details className="assistant-inline-completed" data-reading-key={`${turnId}:tool:${anchorId}`} open={expanded} onToggle={event => {
    if (event.target !== event.currentTarget) return;
    const next = event.currentTarget.open;
    if (next === expanded) return;
    setManualOpen(next);
    for (const tool of tools) reading?.save(readingKey(tool), next);
    if (single) reading?.save(`${readingKey(single)}:receipt`, next);
  }}>
    <summary><ToolIcon tools={tools}/>
      {tools.length === 1 ? <ToolName tool={tools[0]}/> : <span className="assistant-activity-name">{completedToolSummary(tools)}</span>}
      <ChevronRight className="assistant-activity-chevron" aria-hidden size={14}/></summary>
    <ol className="assistant-inline-receipts" aria-label="操作回执">{tools.map(tool => {
      const summary = receiptText(tool.summary);
      return <li key={tool.id}>
        {single ? <p>{singleReceipt}</p> : <CompletedToolReceipt tool={tool}
          summary={summary && !reply.includes(summary) ? summary : null}
          readingKey={`${readingKey(tool)}:receipt`} reading={reading}/>}
      </li>;
    })}</ol>
  </details>;
}

export function TurnToolActivity({ tools, turnTools, turn, reading, surfacedElsewhere = "", recoveryToolId, recovery }: {
  tools: TurnTool[]; turnTools: TurnTool[]; turn: AssistantConversationTurn; reading?: TurnReadingState; surfacedElsewhere?: string;
  recoveryToolId?: number; recovery?: ReactNode;
}) {
  const rows: ReactNode[] = [];
  let completed: TurnTool[] = [];
  function addCompleted() {
    if (!completed.length) return;
    const anchor = completed.find(tool => reading?.get(`${turn.id}:tool:${tool.id}`, false)) ?? completed[0];
    rows.push(<CompletedTools key={anchor.id} anchorId={anchor.id} tools={completed} turnId={turn.id} reading={reading} reply={surfacedElsewhere}/>);
    completed = [];
  }
  for (const tool of tools) {
    if (tool.state === "succeeded") {
      completed.push(tool);
      continue;
    }
    addCompleted();
    const explicitNotSubmitted = tool.state === "failed" && tool.failure?.submission_effect === "not_submitted";
    const recoveredByLaterAttempt = turn.status === "completed" && explicitNotSubmitted
      && turnTools.slice(turnTools.indexOf(tool) + 1).some(candidate => candidate.state === "succeeded"
        && candidate.label === tool.label && candidate.target === tool.target);
    if (recoveredByLaterAttempt) {
      const historicalNotes = [publicExecutionText(tool.failure?.reason), publicExecutionText(tool.failure?.impact),
        publicExecutionText(tool.failure?.repair_action)].filter((note): note is string => Boolean(note));
      rows.push(<div key={tool.id} className="assistant-inline-history-failure">
        <div className="assistant-activity-row"><CircleAlert aria-hidden size={14}/><ToolName tool={tool}/>
          <span className="assistant-activity-state">本次尝试未执行</span></div>
        {historicalNotes.length ? <details className="assistant-inline-history-details">
          <summary>查看历史失败</summary>
          {historicalNotes.map(note => <p key={note}>{note}</p>)}
        </details> : null}
      </div>);
      continue;
    }
    if (tool.state === "running" || tool.state === "waiting") {
      const running = tool.state === "running";
      const observation = receiptText(tool.summary);
      rows.push(<div key={tool.id} className="assistant-tool-observation">
        <div className="assistant-activity-row">
          <ToolIcon tools={[tool]}/>
          <span className="assistant-activity-status" role="status"><ToolName tool={tool} running={running}/></span>
          {running ? <ElapsedTime at={tool.startedAt}/> : <span className="assistant-activity-state">等待确认</span>}
        </div>
        {observation && !surfacedElsewhere.includes(observation) ? <p>{observation}</p> : null}
        {running && tool.progress !== undefined ? <progress aria-label={toolLabel(tool)} value={tool.progress} max={1}/> : null}
      </div>);
      continue;
    }
    if (tool.state === "cancelled") {
      rows.push(<div key={tool.id} className="assistant-inline-failure" data-cancelled="true">
        <div className="assistant-activity-row"><CircleAlert aria-hidden size={14}/><ToolName tool={tool}/>
          <span className="assistant-activity-state">已取消</span></div>
        <p>本轮已停止，未取得这次工具调用的回执。</p>
      </div>);
      continue;
    }
    const reason = tool.state === "unreturned" ? "此调用没有返回，后台作业是否完成仍待核对。"
      : publicExecutionText(tool.failure?.reason) ?? receiptText(tool.summary);
    const unknown = tool.state === "unreturned" || tool.failure?.submission_effect === "unknown";
    const notes = [reason, publicExecutionText(tool.failure?.impact), recovery && tool.id === recoveryToolId ? null : publicExecutionText(tool.failure?.repair_action)]
      .filter((note): note is string => Boolean(note && !surfacedElsewhere.includes(note)));
    rows.push(<div key={tool.id} className="assistant-inline-failure" role={tool.failure && notes.length ? "alert" : undefined} data-unknown={unknown || undefined}>
      <div className="assistant-activity-row"><CircleAlert aria-hidden size={14}/><ToolName tool={tool}/>
        <span className="assistant-activity-state">{tool.state === "unreturned" ? "未收到结果" : unknown ? "结果待核实" : "未完成"}</span></div>
      {[...new Set(notes)].map(note => <p key={note}>{note}</p>)}
      {unknown && !recovery ? <p>先查询原请求。</p> : null}
      {tool.id === recoveryToolId ? recovery : null}
    </div>);
  }
  addCompleted();
  return <div className="assistant-inline-activity" role="group" aria-label="本轮操作">{rows}</div>;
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
        const label = hasTiming || !hasPublicTools ? publicToolLabel(start?.label) ?? publicToolLabel(end?.label) : null;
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
