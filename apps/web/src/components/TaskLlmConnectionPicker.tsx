"use client";

import { Cloud, Settings2 } from "lucide-react";
import { useId, useRef } from "react";
import { Button } from "./ui/button";
import type { useTaskLlmConnection } from "./useTaskLlmConnection";
import "./TaskLlmConnectionPicker.css";

export function TaskLlmConnectionPicker({ model, disabled, allowOverride }: {
  model: ReturnType<typeof useTaskLlmConnection>;
  disabled: boolean;
  allowOverride: boolean;
}) {
  const id = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const selected = model.original?.connection ?? model.selected;
  const label = selected?.model ?? "默认连接";
  const open = model.open && !disabled && !model.original && !model.blocked;
  const selectedConnection = model.catalog?.items.find(item =>
    item.connection_id === model.selected?.connection_id && item.revision === model.selected.revision
      && item.model === model.selected.model);
  function close() { model.toggle(); trigger.current?.focus(); }
  if (!model.scope) return null;

  return <div className="task-llm-picker" onKeyDown={event => {
    if (event.key === "Escape" && open) { event.stopPropagation(); close(); }
  }}>
    <Button ref={trigger} variant="ghost" type="button" title={label} aria-label={`本轮模型：${label}`}
      aria-expanded={open} aria-controls={open ? id : undefined}
      disabled={disabled || Boolean(model.original) || model.blocked} onClick={model.toggle}>
      <Settings2 size={14} aria-hidden="true"/><span>{label}</span>
    </Button>
    {open ? <div id={id} className="task-llm-options" role="group" aria-label="选择本轮模型">
      <Button variant="ghost" type="button" aria-pressed={!selected} onClick={() => { model.pick(); trigger.current?.focus(); }}>默认连接</Button>
      {model.catalog?.items.map(item => <Button key={item.connection_id} variant="ghost" type="button"
        disabled={!allowOverride || item.configured === false || model.catalog?.status !== "ready"}
        aria-pressed={selected?.connection_id === item.connection_id && selected.revision === item.revision && selected.model === item.model}
        onClick={() => { model.pick(item); trigger.current?.focus(); }}>
        <Cloud size={14} aria-hidden="true"/><span>{item.provider === "deepseek" ? "DeepSeek" : "MiniMax"} · {item.model}
          {item.configured === true ? "" : item.configured === false ? " · 连接未配置" : " · 发送时核对"}</span>
      </Button>)}
      {model.catalog?.status === "loading" ? <p role="status">正在读取已保存的连接…</p> : null}
      {model.catalog?.status === "ready" && !model.catalog.items.length ? <p>还没有额外连接。<a href="/settings">打开设置</a></p> : null}
      {model.catalog?.status === "unavailable" ? <p role="status">暂时无法核对已保存的连接。 <Button type="button" variant="ghost" onClick={model.load}>重新读取连接</Button></p> : null}
      {!allowOverride ? <p>当前素材对话使用默认连接。</p> : null}
    </div> : null}
    {model.selected && !model.original && model.ready && allowOverride && selectedConnection?.configured === null
      ? <span className="assistant-input-status">发送时核对</span> : null}
    {model.deviceUnavailable && !model.original ? <span className="assistant-input-status" role="status">
      暂时无法核实设备权限，要求未发送。请稍后再试。
    </span> : null}
    {model.connectionUnavailable && !model.original ? <span className="assistant-input-status" role="status">
      本次所选连接不可用，要求未发送。请重新选择模型或<a href="/settings">到设置核对连接</a>。
    </span> : null}
    {model.selected && !model.original && !model.connectionUnavailable && (!model.ready || !allowOverride) && !open ? <span className="assistant-input-status" role="status">
      {!allowOverride ? "素材对话只使用默认连接" : "请重新核对本轮模型"}
    </span> : null}
  </div>;
}
