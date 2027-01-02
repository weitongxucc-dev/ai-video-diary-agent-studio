"use client";

import { Check, ChevronDown, Cpu, ExternalLink, Search } from "lucide-react";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "./ui/dropdown-menu";
import { InputGroup, InputGroupInput } from "./ui/input-group";
import { useRef, useState, type KeyboardEvent } from "react";
import { Button } from "./ui/button";
import { Popover, PopoverContent, PopoverTitle, PopoverTrigger } from "./ui/popover";
import type { AssistantDefaultLlm } from "@/lib/types/assistant";
import { providerLabel, thinkingLevelLabel } from "./dialog-model-options";
import type { useTaskLlmConnection } from "./useTaskLlmConnection";
import "./TaskLlmConnectionPicker.css";

function navigateOptions(event: KeyboardEvent<HTMLDivElement>) {
  if (event.target instanceof HTMLSelectElement || event.nativeEvent.isComposing) return;
  if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
  const options = [...event.currentTarget.querySelectorAll<HTMLElement>("[data-model-option]:not(:disabled)")];
  if (!options.length) return;
  event.preventDefault();
  const active = options.indexOf(document.activeElement as HTMLElement);
  const next = event.key === "Home" ? 0 : event.key === "End" ? options.length - 1
    : event.key === "ArrowDown" ? (active + 1) % options.length : active < 1 ? options.length - 1 : active - 1;
  options[next].focus();
}

export function TaskLlmConnectionPicker({ model, defaultLlm, disabled, allowOverride, combined }: {
  combined?: boolean;
  model: ReturnType<typeof useTaskLlmConnection>;
  defaultLlm?: AssistantDefaultLlm | null;
  disabled: boolean;
  allowOverride: boolean;
}) {
  const strength = useRef<HTMLSelectElement>(null);
  const [query,setQuery] = useState("");
  const [filter,setFilter] = useState("");
  const [strengthOpen,setStrengthOpen] = useState(false);
  if (!model.scope) return null;
  const { preferences, workspaceModel, effectiveKey, options, catalog, intendedModel } = model;
  const original = model.original?.connection;
  const originalOption = original && [workspaceModel, ...options].find(option => option?.connection_id === original.connection_id
    && option.model === original.model && (original.provider === undefined || option.provider === original.provider));
  const defaultLabel = workspaceModel?.name ?? defaultLlm?.name ?? defaultLlm?.model
    ?? (defaultLlm === null ? "未能读取默认模型" : providerLabel(defaultLlm?.provider));
  const activeLabel = original ? originalOption?.name ?? original.model
    : allowOverride ? intendedModel?.name ?? (model.selectionBlocked && preferences.defaultModel ? "所选模型待核对" : defaultLabel) : defaultLabel;
  const followsWorkspace = !original ? !effectiveKey || effectiveKey === workspaceModel?.key : original.connection_id === "default";
  const provider = original?.provider ?? originalOption?.provider ?? intendedModel?.provider ?? defaultLlm?.provider;
  const prefix = provider ? `${provider} ` : "";
  const capsuleLabel = prefix && activeLabel.toLowerCase().startsWith(prefix.toLowerCase())
    ? activeLabel.slice(prefix.length) : activeLabel;
  const thinking = original ? original.thinking_level : model.effort ?? (followsWorkspace ? defaultLlm?.thinking_level : undefined);
  const currentStrength = thinking ? thinkingLevelLabel[thinking] : "跟随模型";
  const locked = disabled || Boolean(original) || model.blocked;
  if (model.overrideIncompatible) return <Button type="button" variant="ghost" className="task-llm-capsule"
    disabled={locked} title={`${intendedModel?.name ?? "所选模型"}无法用于当前内容`}
    onClick={model.cancelTemporarySelection}>
    <span className="task-llm-capsule-name">改用工作区默认模型</span>
  </Button>;

  const showModel = !allowOverride || preferences.showModel;
  const showStrength = allowOverride && preferences.showThinking
    && (model.thinkingLevels.length > 0 || Boolean(original?.thinking_level));
  const together = combined && showModel && showStrength;
  const open = showModel && model.open && !locked;
  const pinned = new Set(preferences.pinnedModels);
  const isPinned = (option: typeof workspaceModel) => {
    const key = option?.key ?? workspaceModel?.key;
    return key ? Number(pinned.has(key)) : 0;
  };
  const choices = [null, ...options].sort((a, b) => isPinned(b) - isPinned(a));
  const names = new Map<string, number>();
  for (const option of options) names.set(option.name, (names.get(option.name) ?? 0) + 1);
  const canAdjust = !locked && model.thinkingLevels.length > 0 && !model.connectionUnavailable && !model.deviceUnavailable;

  const providers = [...new Set([workspaceModel?.provider ?? defaultLlm?.provider, ...options.map(option=>option.provider)].filter(value=>value != null))];
  const matches = choices.filter(option => {
    const owner = option?.provider ?? workspaceModel?.provider ?? defaultLlm?.provider;
    return (!filter || owner === filter) && [option?.name ?? defaultLabel,option?.model,owner,providerLabel(owner)]
      .some(label=>label?.toLowerCase().includes(query.trim().toLowerCase()));
  });
  function reset() { setQuery(""); setFilter(""); }
  function pick(option?: typeof options[number]) { model.pick(option); setStrengthOpen(false); }
  const popup = <PopoverContent align="end" className="task-llm-options chat-model" onKeyDown={navigateOptions}
    initialFocus={strengthOpen ? strength : undefined}>
        <PopoverTitle className="assistant-visually-hidden">选择模型</PopoverTitle>
        <InputGroup className="chat-search">
          <Search size={16} aria-hidden/>
          <InputGroupInput aria-label="搜索模型" placeholder="搜索模型" value={query} onChange={event=>setQuery(event.target.value)}/>
          {providers.length > 1 && <DropdownMenu>
            <DropdownMenuTrigger render={<Button variant="ghost" type="button"/>} aria-label="按供应商筛选">
              {filter ? providerLabel(filter) : "全部"}<ChevronDown size={12}/>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuItem onClick={()=>setFilter("")}>全部</DropdownMenuItem>
              {providers.map(name=><DropdownMenuItem key={name} onClick={()=>setFilter(name)}>{providerLabel(name)}</DropdownMenuItem>)}
            </DropdownMenuContent>
          </DropdownMenu>}
        </InputGroup>
        <div role="group" aria-label="选择本轮模型" className="task-llm-choices">
          {matches.map(option => {
            if (!option) return <Button key="workspace-default" variant="ghost" type="button" data-model-option
              aria-pressed={followsWorkspace} onClick={() => pick()}>
              <Cpu size={14} aria-hidden="true"/><span>{defaultLabel}<small>工作区默认</small></span>
              {followsWorkspace ? <Check size={14} aria-hidden="true"/> : null}
            </Button>;
            const chosen = effectiveKey === option.key;
            const showId = (names.get(option.name) ?? 0) > 1 && option.name !== option.model;
            return <Button key={option.key} variant="ghost" type="button" data-model-option aria-pressed={chosen}
              disabled={catalog?.status !== "ready"} onClick={() => pick(option)}>
              <Cpu size={14} aria-hidden="true"/>
              <span>{option.name}<small>{providerLabel(option.provider)}{showId ? ` · ${option.model}` : ""}
                {option.configured === null ? " · 待确认" : ""}</small></span>
              {chosen ? <Check size={14} aria-hidden="true"/> : null}
            </Button>;
          })}
        </div>
        {catalog?.status === "loading" ? <p role="status">正在读取已保存的模型…</p> : null}
        {catalog?.status === "unavailable" ? <p role="status">暂时无法核对已保存的模型。<Button type="button" variant="ghost" data-model-option onClick={model.load}>重新读取连接</Button></p> : null}
        <a className="task-llm-manage" href="/settings?section=model" data-model-option>管理模型连接<ExternalLink size={12} aria-hidden="true"/></a>
        {!matches.length && catalog?.status==="ready" && <p role="status">没有匹配的模型</p>}
        {showStrength && canAdjust && <label className="chat-effort">思考强度
        <select ref={strength} aria-label="本轮思考强度" value={model.effort ?? ""}
          onChange={event => model.pickThinkingLevel(event.target.value)}>
          <option value="">跟随模型</option>
          {model.effort && !model.thinkingLevels.includes(model.effort)
            ? <option value={model.effort} disabled>{thinkingLevelLabel[model.effort]}（需重选）</option> : null}
          {model.thinkingLevels.map(level => <option value={level} key={level}>{thinkingLevelLabel[level]}</option>)}
        </select>
        </label>}
      </PopoverContent>;
  return <div className="task-llm-controls">
    {showModel ? <Popover open={open} onOpenChange={next => { if (next) {reset();setStrengthOpen(false);} if (next !== model.open) model.toggle(); }}>
      <PopoverTrigger render={<Button variant="ghost" type="button" className="task-llm-capsule"/>}
        title={activeLabel} aria-label={`本轮模型：${activeLabel}${together ? "，思考强度："+currentStrength : ""}`} disabled={locked || !allowOverride}
        onKeyDown={event => {
          if (!open && !locked && (event.key === "ArrowDown" || event.key === "ArrowUp")) {
            event.preventDefault(); model.toggle();
          }
        }}>

        <span className="task-llm-capsule-name">{capsuleLabel}</span>
        {together && <span className="task-llm-capsule-name task-llm-strength">{currentStrength}</span>}
      </PopoverTrigger>
      {open && popup}
    </Popover> : null}
    {showStrength && !together ? <Popover open={strengthOpen && canAdjust} onOpenChange={next=>{
      if(next) {reset(); if(!catalog) model.load();}
      setStrengthOpen(next);
    }}>
      <PopoverTrigger render={<Button variant="ghost" type="button" className="task-llm-capsule task-llm-strength"/>}
        aria-label={`本轮思考强度：${currentStrength}`} title={`思考强度：${currentStrength}`} disabled={!canAdjust}>
        <span className="task-llm-capsule-name">{currentStrength}</span>
      </PopoverTrigger>
      {strengthOpen && canAdjust && popup}
    </Popover> : null}
  </div>;
}
