"use client";

import { AudioLines, Captions, Clapperboard, FileText, Film, Layers, Paperclip, BookOpen, Sticker, UserRound, X } from "lucide-react";
import { referenceCapacity } from "../agent-chat/content";
import { useEffect, useRef, useState } from "react";
import { assistantReferenceKey, locateAssistantReference, type SelectedAssistantReference } from "@/lib/assistant-reference";
import { Button } from "./button";
import { Tooltip } from "./tooltip";
import { ReferencePreview } from "./reference-preview";
import { compactObjectName } from "@/lib/object-display-name";
import { MaterialUsage, type MaterialUsageContext } from "./material-usage";
import { Popover, PopoverContent, PopoverTrigger, PopoverTitle, PopoverClose } from "./popover";
import { TurnPdfPreview } from "./turn-pdf-preview";
import { TurnVideoPreview } from "./turn-video-preview";
import { displaySkillVersion } from "../assistant-skill-choices";
import type { AssistantCatalogResourceReference } from "@/lib/types/assistant";

const labels = { shot: "镜头", narration: "配音", audio: "音轨", subtitle: "字幕", effect: "效果", material: "素材", person: "人物", voice: "声音", knowledge: "资料", turn_pdf: "PDF", turn_video: "视频", skill: "制作技能", catalog_resource: "贴纸" };
const icons = { shot: Clapperboard, narration: AudioLines, audio: AudioLines, subtitle: Captions, effect: Layers, material: Film, person: UserRound, voice: AudioLines, knowledge: FileText, turn_pdf: FileText, turn_video: Film, skill: BookOpen, catalog_resource: Sticker };
function time(ms: number) {
  const seconds = (ms % 60000 / 1000).toFixed(3).padStart(6, "0").replace(/\.?0+$/, "");
  return `${Math.floor(ms / 60000).toString().padStart(2, "0")}:${seconds}`;
}

export function CatalogResourceReferenceDetails({ item }: { item: AssistantCatalogResourceReference }) {
  return <details>
    <summary>{item.label} · v{item.version}</summary>
    {item.provenance?.map(source => <p key={`${source.repository}:${source.path}`}>许可 · {source.license}</p>)}
  </details>;
}

export function ReferenceChips({ items, onRemove, usage, conversationId, removalDisabled }: { items: SelectedAssistantReference[]; onRemove: (item: SelectedAssistantReference)=>void; usage?: MaterialUsageContext; conversationId?: string; removalDisabled?: boolean }) {
  const row = useRef<HTMLDivElement>(null);
  const [width,setWidth] = useState(0);
  const shown = width ? referenceCapacity(width,items.length) : 3;
  useEffect(() => {
    const node = row.current;
    if (!node) return;
    const measure = () => setWidth(node.clientWidth);
    const observer = new ResizeObserver(measure);
    measure();
    observer.observe(node);
    return () => observer.disconnect();
  },[items.length]);
  const [expanded, setExpanded] = useState(false);
  useEffect(() => { if (!items.length) setExpanded(false); }, [items.length]);
  if (!items.length) return null;
  return <div ref={row} data-narrow={width < 330 && items.length > 1} className="assistant-reference-chips" aria-label="本轮选中引用">
    <div className="assistant-reference-attached">{items.slice(0, shown).map(item => {
      const Icon = icons[item.kind];
      const selectedSegment = item.kind === "material" && item.selection.scope === "segment";
      const sourceLabel = `查看${labels[item.kind]}：${item.label}`;
      const sourceTitle = selectedSegment ? `${sourceLabel}（本轮引用）` : sourceLabel;
      return <div className="assistant-reference-capsule" key={assistantReferenceKey(item)}>
        {item.kind === "turn_pdf" ? conversationId && <TurnPdfPreview attachment={item} conversationId={conversationId}/>
          : item.kind === "turn_video" ? conversationId && <TurnVideoPreview attachment={item} conversationId={conversationId}/>
          : item.kind === "skill" ? <span title={`${item.label} · ${item.version}`}>{item.label} · {displaySkillVersion(item.version)}</span>
          : item.kind === "catalog_resource" ? <Button type="button" variant="ghost" className="assistant-reference-open" onClick={() => setExpanded(true)}><Icon size={16} aria-hidden/><span>{compactObjectName(item.label)} · v{item.version}</span></Button>
          : <Button variant="ghost" className="assistant-reference-open" title={sourceTitle} aria-label={sourceTitle} onClick={() => locateAssistantReference(item)}>
          {item.kind === "material" ? <ReferencePreview assetId={item.selection.asset_id}/> : <Icon size={16} aria-hidden/>}
          <span><span>{compactObjectName(item.label)}</span>{selectedSegment ? " · 引用" : null}</span>
        </Button>}
        <MaterialUsage reference={item} context={usage}/>
        <Button variant="ghost" size="icon" disabled={removalDisabled} aria-label={`移除引用：${item.label}`} title="移除引用" onClick={()=>onRemove(item)}><X size={12}/></Button>
      </div>;
    })}</div>
    <Popover open={expanded} onOpenChange={setExpanded}>
      <Tooltip label={`查看全部 ${items.length} 项引用及来源范围`}><PopoverTrigger render={<Button variant="ghost"/>} className="assistant-reference-summary" aria-label={`查看本轮 ${items.length} 项引用`}>
        <Paperclip size={14} aria-hidden/>{items.length > shown ? <span>+{items.length - shown}</span> : null}
      </PopoverTrigger></Tooltip>
      <PopoverContent className="assistant-reference-popover">
        <div className="assistant-reference-heading"><PopoverTitle>本轮引用 · {items.length}</PopoverTitle><PopoverClose render={<Button variant="ghost" size="icon"/>} aria-label="关闭引用列表"><X size={16}/></PopoverClose></div>
        <ul className="assistant-reference-list">{items.map(item => {
      const Icon = icons[item.kind];
      const range = "start_ms" in item && item.start_ms != null && item.end_ms != null ? ` · ${item.kind === "turn_video" ? "原片" : "时间线"} ${time(item.start_ms)}–${time(item.end_ms)}` : "";
      const locator = item.kind === "knowledge" && item.locator ? ` · ${item.locator}` : "";
      const fixed = "version" in item || item.kind === "material" && Boolean(item.selection.expected_updated_at);
      const version = item.kind === "skill" ? ` · ${displaySkillVersion(item.version)}` : fixed ? " · 已固定版本" : "";
      const scope = item.kind === "material" ? item.selection.scope === "segment" ? " · 源片段" : " · 整条素材" : "";
      const name = `${labels[item.kind]} · ${item.label}${scope}${locator}${range}${version}`;
      return <li className="assistant-reference-item" key={assistantReferenceKey(item)}>
        {item.kind === "turn_pdf" ? conversationId && <TurnPdfPreview attachment={item} conversationId={conversationId}/>
          : item.kind === "turn_video" ? conversationId && <TurnVideoPreview attachment={item} conversationId={conversationId}/>
          : item.kind === "skill" ? <span title={item.version}>{name}</span>
          : item.kind === "catalog_resource" ? <CatalogResourceReferenceDetails item={item}/>
          : <Button variant="ghost" className="assistant-reference-locate" title={name} aria-label={`定位${name}`} onClick={()=>{ setExpanded(false); locateAssistantReference(item); }}><Icon size={16} aria-hidden/><span>{item.label}<small>{labels[item.kind]}{scope}{locator}{range}{version}</small></span></Button>}
        <Button variant="ghost" size="icon" disabled={removalDisabled} aria-label={`取消${labels[item.kind]}引用：${item.label}${locator}${range}`} title="移除引用" onClick={()=>onRemove(item)}><X size={16} aria-hidden/></Button>
      </li>;
    })}</ul>
      </PopoverContent>
    </Popover>
  </div>;
}
