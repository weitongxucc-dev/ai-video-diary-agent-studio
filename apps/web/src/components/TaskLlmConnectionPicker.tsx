"use client";

import { Check, ChevronDown, Cloud } from "lucide-react";
import { Button } from "./ui/button";
import { Popover, PopoverContent, PopoverTitle, PopoverTrigger } from "./ui/popover";
import type { TaskLlmThinkingLevel } from "@/lib/types/assistant";
import type { useTaskLlmConnection } from "./useTaskLlmConnection";
import "./TaskLlmConnectionPicker.css";

const thinkingLevelLabel: Record<TaskLlmThinkingLevel, string> = {
  off: "关闭", minimal: "极低", low: "低", medium: "中", high: "高", xhigh: "很高", max: "最高",
};

function connectionLabel(id?: string) {
  if (id === "deepseek") return "DeepSeek";
  if (id === "minimax") return "MiniMax";
  return "默认模型";
}

export function TaskLlmConnectionPicker({ model, disabled, allowOverride }: {
  model: ReturnType<typeof useTaskLlmConnection>;
  disabled: boolean;
  allowOverride: boolean;
}) {
  if (!model.scope) return null;
  const selected = model.original?.connection ?? model.selected;
  const label = connectionLabel(selected?.connection_id);
  const thinking = selected?.thinking_level;
  const thinkingLabel = thinking === undefined ? null : thinkingLevelLabel[thinking];
  const thinkingOutdated = thinking !== undefined && !model.thinkingLevels.includes(thinking);
  const locked = disabled || Boolean(model.original) || model.blocked;
  const open = model.open && !locked;
  const selectedConnection = model.catalog?.items.find(item =>
    item.connection_id === selected?.connection_id && item.revision === selected.revision && item.model === selected.model);

  return <Popover open={open} onOpenChange={next => { if (next !== model.open) model.toggle(); }}>
    <PopoverTrigger render={<Button variant="ghost" type="button" className="task-llm-capsule"/>}
      title={thinkingLabel ? `${label} · 思考${thinkingLabel}` : label}
      aria-label={`本轮模型：${label}${thinkingLabel ? `，思考${thinkingLabel}` : ""}`} disabled={locked}>
      <Cloud size={14} aria-hidden="true"/><span>{label}</span>
      {thinkingLabel ? <span className="task-llm-effort">思考{thinkingLabel}</span> : null}
      <ChevronDown size={12} aria-hidden="true"/>
    </PopoverTrigger>
    <PopoverContent className="task-llm-options">
      <PopoverTitle className="task-llm-title">本轮模型</PopoverTitle>
      <div role="group" aria-label="选择本轮模型" className="task-llm-choices">
        <Button variant="ghost" type="button" aria-pressed={!selected} onClick={() => model.pick(undefined, true)}>
          <Cloud size={14} aria-hidden="true"/><span>默认模型</span>{!selected ? <Check size={14} aria-hidden="true"/> : null}
        </Button>
        {model.catalog?.items.map(item => {
          const current = selectedConnection?.connection_id === item.connection_id;
          return <Button key={item.connection_id} variant="ghost" type="button" aria-pressed={current}
            disabled={!allowOverride || item.configured === false || model.catalog?.status !== "ready"}
            onClick={() => model.pick(item, true)}>
            <Cloud size={14} aria-hidden="true"/><span>{connectionLabel(item.connection_id)}
              {item.configured === false ? <small>尚未连接</small> : item.configured === null ? <small>发送时核对</small> : null}</span>
            {current ? <Check size={14} aria-hidden="true"/> : null}
          </Button>;
        })}
      </div>
      {model.catalog?.status === "loading" ? <p role="status">正在读取已保存的模型…</p> : null}
      {model.catalog?.status === "ready" && !model.catalog.items.length ? <p>还没有额外模型。<a href="/settings?section=model">打开设置</a></p> : null}
      {model.catalog?.status === "unavailable" ? <p role="status">暂时无法核对已保存的模型。<Button type="button" variant="ghost" onClick={model.load}>重新读取连接</Button></p> : null}
      {!allowOverride ? <p>素材对话使用默认模型。</p> : null}
      {allowOverride && model.thinkingLevels.length > 0 ? <label className="task-llm-thinking">
        <span>思考强度</span>
        <select aria-label="本轮思考强度" value={thinking ?? ""}
          disabled={model.connectionUnavailable || selectedConnection?.configured === false}
          onChange={event => model.pickThinkingLevel(event.target.value)}>
          <option value="">不指定</option>
          {thinkingOutdated ? <option value={thinking} disabled>{thinkingLevelLabel[thinking]}（需重选）</option> : null}
          {model.thinkingLevels.map(level => <option value={level} key={level}>{thinkingLevelLabel[level]}</option>)}
        </select>
      </label> : null}
    </PopoverContent>
  </Popover>;
}
