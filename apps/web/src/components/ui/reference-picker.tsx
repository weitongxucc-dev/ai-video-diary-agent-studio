"use client";
import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import type { SelectedAssistantReference } from "@/lib/assistant-reference";
import { Plus, Search, X, ArrowLeft, Paperclip, AtSign, BookOpen, SlidersHorizontal } from "lucide-react";
import { getProductionMaterials } from "@/lib/api/materials";
import type { MaterialAsset } from "@/lib/types";
import { useAssistantReferenceStatus, useAssistantSelection } from "../AssistantConversationProvider";
import { workspaceNavigationHref } from "../workbench/context";
import { useWorkbenchTarget } from "../workbench/WorkbenchTarget";
import { Button } from "./button";
import { Popover, PopoverContent, PopoverTrigger, PopoverTitle, PopoverClose } from "./popover";
import { ReferencePreview } from "./reference-preview";
import { SourceWindowPicker } from "./source-window-picker";
import { TurnVideoPicker } from "./turn-video-picker";

export function ReferencePicker({conversationId, open, onOpenChange, onAdded, menu}: {
  conversationId?: string; open:boolean; onOpenChange:(open:boolean)=>void; onAdded:(item?:SelectedAssistantReference)=>void;
  menu?: {browse:boolean; setBrowse:(value:boolean)=>void; skills:()=>void; settings:()=>void; disabled:boolean};
}) {
  const selection=useAssistantSelection();
  const referenceStatus = useAssistantReferenceStatus();
  const pdfInput = useRef<HTMLInputElement>(null);
  const [pdfAttempt, setPdfAttempt] = useState<{file: File; error: string | null} | null>(null);
  const uploadingPdf = useRef(false);
  const pdfAttemptEpoch = useRef(0);
  useEffect(() => () => { pdfAttemptEpoch.current++; }, []);
  const { targetId } = useWorkbenchTarget();
  const search = useRef<HTMLInputElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const [attachment,setAttachment]=useState(false);
  const instant = !!menu;
  const browse = !menu || menu.browse;
  const [query,setQuery]=useState("");
  const queryRef=useRef(query);queryRef.current=query;
  const searchTerm = instant ? query : "";
  const [assets,setAssets]=useState<MaterialAsset[]>([]);
  const [error,setError]=useState<string|null>(null);
  const [loading,setLoading]=useState(false);
  const [revision,setRevision]=useState(0);
  useEffect(()=>{
    if(!open || !browse)return;
    let active=true;setLoading(true);setError(null);
    void getProductionMaterials({limit:20,query:queryRef.current}).then(result=>{if(active)setAssets(result.assets);})
      .catch(()=>{if(active)setError("素材服务不可读取，请稍后重试。");})
      .finally(()=>{if(active)setLoading(false);});
    return()=>{active=false;};
  },[open,revision,browse,searchTerm]);
  useEffect(() => {
    if (open && browse && instant) search.current?.focus();
  },[open,browse,instant]);
  function add(item: SelectedAssistantReference) {
    if (!selection) return;
    selection.select([item],true);
    setAttachment(false);
    onAdded(item);
    onOpenChange(false);
  }
  async function addPdf(file: File) {
    if (!selection?.attachPdf || uploadingPdf.current) return;
    uploadingPdf.current = true;
    const epoch = ++pdfAttemptEpoch.current;
    setPdfAttempt({file, error: null});
    try {
      await selection.attachPdf(file);
      if (epoch !== pdfAttemptEpoch.current) return;
      setPdfAttempt(null);
      onOpenChange(false);
    } catch (cause) {
      if (epoch === pdfAttemptEpoch.current) {
        setPdfAttempt({file, error: !instant && cause instanceof Error ? cause.message : "附件未保存，请重试。"});
      }
    } finally {
      uploadingPdf.current = false;
    }
  }
  if(!selection)return null;
  return <Popover open={open} onOpenChange={next => { if (next) menu?.setBrowse(false); setAttachment(false); onOpenChange(next); }}>
    <PopoverTrigger ref={trigger} render={<Button variant="ghost" size="icon"/>} aria-label={menu ? "添加附件、引用或技能" : "添加素材引用"} title={menu ? "添加附件、引用或技能" : "添加素材引用，也可以输入 @"}><Plus size={16}/></PopoverTrigger>
    <PopoverContent className="assistant-reference-popover" finalFocus={menu && browse
      ? () => trigger.current?.form?.querySelector<HTMLElement>('[role="textbox"]') ?? trigger.current
      : undefined}>
      {menu && !browse ? <div className="chat-add">
        <PopoverTitle className="assistant-visually-hidden">添加到对话</PopoverTitle>
        <Button variant="ghost" type="button" onClick={() => {setAttachment(true);menu.setBrowse(true);}}><Paperclip size={16}/>添加附件</Button>
        <Button variant="ghost" type="button" onClick={() => {setAttachment(false);menu.setBrowse(true);}}><AtSign size={16}/>引用素材</Button>
        <Button variant="ghost" type="button" disabled={menu.disabled} onClick={menu.skills}><BookOpen size={16}/>添加制作技能</Button>
        <Button variant="ghost" type="button" onClick={menu.settings}><SlidersHorizontal size={16}/>剪辑设置</Button>
      </div> : <>
      <div className="assistant-reference-heading">{menu && <Button type="button" variant="ghost" size="icon" aria-label="返回添加菜单" onClick={()=>menu.setBrowse(false)}><ArrowLeft size={16}/></Button>}<PopoverTitle>{attachment ? "添加附件":"添加素材引用"}</PopoverTitle><PopoverClose render={<Button variant="ghost" size="icon"/>} aria-label="关闭素材选择"><X size={16}/></PopoverClose></div>
      <div className="assistant-reference-list">
      {attachment && !selection.attachPdf && !selection.attachVideo && <p>请从素材库选择已有附件，本轮暂不支持本地上传。</p>}
      {selection.attachPdf ? <div>
        <input ref={pdfInput} type="file" accept="application/pdf,.pdf" hidden onChange={event => {
          const file = event.currentTarget.files?.[0];
          event.currentTarget.value = "";
          if (file) void addPdf(file);
        }}/>
        <Button type="button" variant="ghost" disabled={referenceStatus.pending} onClick={() => pdfInput.current?.click()}>
          {selection.items.some(item => item.kind === "turn_pdf") ? "替换" : "添加"}本地 PDF · 仅本轮使用
        </Button>
        {pdfAttempt?.error ? <div><p role="alert">{pdfAttempt.error}</p>
          <Button type="button" variant="ghost" disabled={referenceStatus.pending} onClick={() => void addPdf(pdfAttempt.file)}>重试 PDF 上传</Button>
        </div> : pdfAttempt ? <p role="status">正在保存 PDF…</p> : null}
      </div> : null}
      {open && conversationId && selection.attachVideo && selection.version !== undefined ? <TurnVideoPicker
        conversationId={conversationId}
        referenceVersion={selection.version}
        pending={referenceStatus.pending}
        onAttach={selection.attachVideo}
        onSaved={() => { onAdded(); onOpenChange(false); }}
      /> : null}
      <div className="assistant-reference-search"><Search size={16}/><input ref={search} aria-label="搜索引用素材" placeholder="搜索文件、画面或标签" value={query} onChange={event=>{if(instant)setLoading(true);setQuery(event.target.value);}} onKeyDown={event=>{if(event.nativeEvent.isComposing || event.keyCode === 229)return;
        if(event.key==="ArrowDown" || event.key==="Enter"){
          event.preventDefault();
          const first = event.currentTarget.closest(".assistant-reference-list")?.querySelector<HTMLButtonElement>(".assistant-reference-locate");
          if(event.key==="ArrowDown") first?.focus();
          else if(menu && first) first.click();
          else setRevision(value=>value+1);
        }}}/><Button variant="ghost" onClick={()=>setRevision(value=>value+1)}>搜索</Button></div>
      {loading?<p role="status">正在读取素材…</p>:error?<p role="alert">{error}<Button variant="ghost" onClick={()=>setRevision(value=>value+1)}>重试</Button></p>:<ul className="assistant-reference-list" onKeyDown={event=>{
        if(event.key!=="ArrowDown" && event.key!=="ArrowUp") return;
        const options=Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>(".assistant-reference-locate"));
        const index=options.indexOf(event.target as HTMLButtonElement);
        if(index<0) return;
        event.preventDefault();
        (options[index+(event.key==="ArrowDown"?1:-1)] ?? search.current)?.focus();
      }}>{assets.map(asset=><li key={asset.id}><Button variant="ghost" className="assistant-reference-locate" disabled={Boolean(pdfAttempt && !pdfAttempt.error)} onClick={()=>{
        add({kind:"material",label:asset.file_name,selection:{scope:"asset",asset_id:asset.id,expected_updated_at:asset.updated_at}});
      }}><ReferencePreview assetId={asset.id} mediaType={asset.media_type}/><span>{asset.file_name}<small>{asset.media_type === "audio" ? "音频" : asset.media_type === "image" ? "图片" : "视频"} · 整条素材</small></span></Button>
        {!targetId && asset.media_type === "video" && asset.duration_seconds ? <SourceWindowPicker
          duration={asset.duration_seconds} disabled={referenceStatus.pending} onSelect={window => {
            add({kind:"material", label:`${asset.file_name} · ${window.start_ms / 1000}–${window.end_ms / 1000} 秒`,
              selection:{scope:"asset",asset_id:asset.id,expected_updated_at:asset.updated_at},source_window:window});
          }}/> : null}</li>)}</ul>}
      {!loading&&!error&&!assets.length?<p>没有找到素材。</p>:null}
      </div>
      <nav className="assistant-reference-links"><Link href={workspaceNavigationHref("/library", Boolean(targetId))} onClick={()=>onOpenChange(false)}>完整素材库与片段</Link><Link href={workspaceNavigationHref("/knowledge", Boolean(targetId))} onClick={()=>onOpenChange(false)}>引用资料</Link><Link href="/profiles" onClick={()=>onOpenChange(false)}>人物与声音</Link></nav></>}
    </PopoverContent>
  </Popover>;
}
