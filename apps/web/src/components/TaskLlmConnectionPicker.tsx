"use client";

import { Check, ChevronDown, Cpu, ExternalLink, SlidersHorizontal } from "lucide-react";
import type { KeyboardEvent } from "react";
import { Button } from "./ui/button";
import { Popover, PopoverContent, PopoverTitle, PopoverTrigger } from "./ui/popover";
import type { TaskLlmThinkingLevel } from "@/lib/types/assistant";
import type { useTaskLlmConnection } from "./useTaskLlmConnection";
import "./TaskLlmConnectionPicker.css";

const thinkingLevelLabel: Record<TaskLlmThinkingLevel, string> = {
  off: "关闭", minimal: "极低", low: "低", medium: "中", high: "高", xhigh: "很高", max: "最高",
};

const modelDirectory = [
  {label: "国内旗舰", entries: ["Kimi · K3.1 Pro", "通义千问 · Qwen4-Max", "智谱 · GLM-5.4", "硅基流动 · SiliconFlow"]},
  {label: "海外旗舰", entries: ["OpenAI · GPT-6.3 Astra", "Claude · Opus 5.6", "Google · Gemini Carbon / Helium", "OpenRouter"]},
  {label: "本机私密", entries: ["Ollama（本机）", "LM Studio（本机）"]},
];

function connectionLabel(id?: string) {
  if (id === "deepseek") return "DeepSeek";
  if (id === "minimax") return "MiniMax";
  return id ? "已保存连接" : "默认连接";
}

function navigateOptions(event: KeyboardEvent<HTMLDivElement>) {
  if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key) || event.target instanceof HTMLSelectElement) return;
  const options = [...event.currentTarget.querySelectorAll<HTMLElement>("[data-model-option]:not(:disabled)")];
  if (!options.length) return;
  event.preventDefault();
  const active = options.indexOf(document.activeElement as HTMLElement);
  const next = event.key === "Home" ? 0 : event.key === "End" ? options.length - 1
    : event.key === "ArrowDown" ? (active + 1) % options.length : active < 1 ? options.length - 1 : active - 1;
  options[next].focus();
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
  const available = model.catalog?.items.filter(item => item.configured === true) ?? [];

  return <Popover open={open} onOpenChange={next => { if (next !== model.open) model.toggle(); }}>
    <PopoverTrigger render={<Button variant="ghost" type="button" className="task-llm-capsule"/>}
      title={thinkingLabel ? `${label} · ${thinkingLabel}` : label}
      aria-label={`本轮模型：${label}${thinkingLabel ? `，思考${thinkingLabel}` : ""}`} disabled={locked}
      onKeyDown={event => { if (!open && (event.key === "ArrowDown" || event.key === "ArrowUp")) { event.preventDefault(); model.toggle(); } }}>
      <SlidersHorizontal size={15} aria-hidden="true"/><span>{label}{thinkingLabel ? ` · ${thinkingLabel}` : ""}</span>
      <ChevronDown size={12} aria-hidden="true"/>
    </PopoverTrigger>
    <PopoverContent className="task-llm-options" onKeyDown={navigateOptions}>
      <PopoverTitle className="task-llm-title">当前可用</PopoverTitle>
      <div role="group" aria-label="选择本轮模型" className="task-llm-choices">
        <Button variant="ghost" type="button" data-model-option aria-pressed={!selected} onClick={() => model.pick(undefined, true)}>
          <SlidersHorizontal size={14} aria-hidden="true"/><span>默认连接<small>跟随工作区设置</small></span>{!selected ? <Check size={14} aria-hidden="true"/> : null}
        </Button>
        {allowOverride ? available.map(item => {
          const current = selectedConnection?.connection_id === item.connection_id;
          return <Button key={item.connection_id} variant="ghost" type="button" data-model-option aria-pressed={current}
            disabled={model.catalog?.status !== "ready"} onClick={() => model.pick(item, true)}>
            <Cpu size={14} aria-hidden="true"/><span>{connectionLabel(item.connection_id)}</span>{current ? <Check size={14} aria-hidden="true"/> : null}
          </Button>;
        }) : null}
      </div>
      {model.catalog?.status === "loading" ? <p role="status">正在读取已保存的模型…</p> : null}
      {model.catalog?.status === "unavailable" ? <p role="status">暂时无法核对已保存的模型。<Button type="button" variant="ghost" data-model-option onClick={model.load}>重新读取连接</Button></p> : null}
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
      <section className="task-llm-directory" aria-label="更多主流模型">
        <h3 className="task-llm-title">更多主流模型</h3>
        {modelDirectory.map(group => <div key={group.label} className="task-llm-choices" role="group" aria-label={group.label}>
          <h4>{group.label}</h4>
          {group.entries.map(entry => <a key={entry} href="/settings?section=model" data-model-option>
            <Cpu size={13} aria-hidden="true"/><span>{entry}</span><small>待配置</small><ExternalLink size={12} aria-hidden="true"/>
          </a>)}
        </div>)}
      </section>
    </PopoverContent>
  </Popover>;
}
