"use client";

import { AppSelect, AppSelectOption } from "@/components/AppSelect";
import Link from "next/link";
import { Search, RefreshCw, X, ChevronRight, Clock3, Plus } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { listScheduledTasks, type ScheduledTask } from "@/lib/api";
import { getAutomationOptions, listAutomations, createAutomation, reviseAutomation, pauseAutomation, listAutomationRuns, retryAutomationRun, previewAutomationRun, confirmAutomationRun, syncAutomationRunSources, type Automation, type AutomationInput, type AutomationOptions, type AutomationRun, type AutomationScope } from "@/lib/automation-api";
import type { CreationPlanPreview } from "@/lib/types";
import { HomeCardDialog } from "./HomeCardDialog";
import styles from "./ScheduledTasksWorkspace.module.css";

const statuses:Record<string,string>={active:"已开启",paused:"已暂停",running:"运行中",waiting_review:"待确认",blocked:"受阻",failed:"失败",completed:"已完成",cancelled:"已取消"};
const stages:Record<string,string>={inputs:"核对输入",trigger:"触发时间",permission:"成员许可",plan:"方案",topic:"选题",script:"文案",make:"制作",narration:"配音",person_render:"人物画面",montage_plan:"故事板",render:"成片",publish:"发布"};
const time=(value:string|null)=>value?new Date(value).toLocaleString("zh-CN",{hour12:false}):"没有后续触发";
const message=(error:unknown)=>error instanceof Error?error.message:"读取自动化失败，请重试。";
function initialInput():AutomationInput {
  const now=new Date(Date.now()+5*60*1000);const local=new Date(now.getTime()-now.getTimezoneOffset()*60000).toISOString().slice(0,16);
  return {name:"",goal:"",template_id:"",template_version:1,trigger:{cadence:"once",timezone:Intl.DateTimeFormat().resolvedOptions().timeZone,start_local:local,window_start:null,window_end:null},source_scope:{connector_ids:[],knowledge_ids:[],material_asset_ids:[]}};
}
function editable(item:Automation):AutomationInput { return {name:item.name,goal:item.goal,template_id:item.template_id,template_version:item.template_version,trigger:{...item.trigger},source_scope:{...item.source_scope}}; }

function ScopeChoices({ label, choices, selected, onToggle }: {
  label: string; choices: readonly { id: string; label: string }[]; selected: string[]; onToggle: (id: string) => void;
}) {
  const [query, setQuery] = useState("");
  const matches = choices.filter(choice => choice.label.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()));
  return <fieldset className={styles.scopeChoices}><legend>{label} · 已选 {selected.length} 项</legend>
    {choices.length > 8 ? <input type="search" aria-label={`搜索${label}`} placeholder={`搜索${label}`} value={query} onChange={event => setQuery(event.target.value)}/> : null}
    <div className={styles.scopeList}>{matches.map(choice => <label className={styles.check} key={choice.id}><input type="checkbox" checked={selected.includes(choice.id)} onChange={() => onToggle(choice.id)}/><span>{choice.label}</span></label>)}</div>
    {!matches.length ? <p>{choices.length ? "没有匹配项，已选内容保持不变。" : "当前没有可用项"}</p> : null}
  </fieldset>;
}

export function ScheduledTasksWorkspace() {
  const [items,setItems]=useState<Automation[]|null>(null),[options,setOptions]=useState<AutomationOptions|null>(null),[error,setError]=useState("");
  const [reading,setReading]=useState(false),[busy,setBusy]=useState(false),[query,setQuery]=useState(""),[filter,setFilter]=useState("all");
  const [selectedId,setSelectedId]=useState<string|null>(null),[runs,setRuns]=useState<AutomationRun[]>([]),[runId,setRunId]=useState<string|null>(null);
  const [editing,setEditing]=useState<"new"|"edit"|null>(null),[draft,setDraft]=useState<AutomationInput>(initialInput),[preview,setPreview]=useState<CreationPlanPreview|null>(null);
  const [legacy,setLegacy]=useState<ScheduledTask[]|null>(null),[legacyError,setLegacyError]=useState("");
  const revision=useRef(0),runRevision=useRef(0),selectedRef=useRef(selectedId);selectedRef.current=selectedId;
  const selected=items?.find(item=>item.id===selectedId)??null,run=runs.find(item=>item.id===runId)??null;

  async function refresh() {
    const current=++revision.current;setReading(true);
    try { const [list,settings]=await Promise.all([listAutomations(),getAutomationOptions()]);if(current!==revision.current)return;setItems(list.items);setOptions(settings);setError(""); }
    catch(cause){if(current===revision.current)setError(message(cause));}
    finally{if(current===revision.current)setReading(false);}
  }
  async function readRuns(id:string) {
    const current=++runRevision.current;
    try {const result=await listAutomationRuns(id);if(current===runRevision.current && selectedRef.current===id)setRuns(result.items);}
    catch(cause){if(current===runRevision.current)setError(message(cause));}
  }
  useEffect(()=>{const reads=revision;const runReads=runRevision;void refresh();const interval=window.setInterval(()=>{if(document.visibilityState==="visible") {void refresh();if(selectedRef.current)void readRuns(selectedRef.current);}},5000);return()=>{window.clearInterval(interval);reads.current++;runReads.current++;};},[]);
  useEffect(()=>{setRuns([]);setRunId(null);setPreview(null);if(selectedId)void readRuns(selectedId);else runRevision.current++;},[selectedId]);
  async function action(operation:()=>Promise<unknown>) {
    setBusy(true);setError("");try{await operation();await refresh();if(selectedRef.current)await readRuns(selectedRef.current);return true;}catch(cause){setError(message(cause));return false;}finally{setBusy(false);}
  }
  const filtered=items?.filter(item=>(filter==="all"||item.status===filter)&&(!query.trim()||[item.name,item.goal,item.template_id].some(value=>value.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()))));
  const closeDetail=()=>{setSelectedId(null);setEditing(null);setRunId(null);setPreview(null);};
  function toggleScope(field:keyof AutomationScope,id:string) {setDraft(current=>({...current,source_scope:{...current.source_scope,[field]:current.source_scope[field].includes(id)?current.source_scope[field].filter(value=>value!==id):[...current.source_scope[field],id]}}));}
  async function save() {
    const saved=await action(async()=>{const item=editing==="edit"&&selected?await reviseAutomation(selected.id,draft,selected.revision):await createAutomation(draft);setSelectedId(item.id);});if(saved)setEditing(null);
  }

  return <section className={styles.page} aria-label="定时任务">
    <div className={styles.toolbar}>
      <label className={styles.search}><Search size={15}/><input aria-label="搜索自动化" value={query} placeholder="搜索定时任务" onChange={event=>setQuery(event.target.value)}/>{query?<button aria-label="清除搜索" type="button" onClick={()=>setQuery("")}><X size={14}/></button>:null}</label>
      <AppSelect aria-label="自动化状态筛选" value={filter} onValueChange={newValue =>setFilter(newValue)}><AppSelectOption value="all">全部状态</AppSelectOption>{Object.entries(statuses).filter(([value])=>!["completed","cancelled"].includes(value)).map(([value,label])=><AppSelectOption key={value} value={value}>{label}</AppSelectOption>)}</AppSelect>
      <button className={styles.refresh} disabled={reading} type="button" aria-label="刷新自动化" onClick={()=>void refresh()}><RefreshCw size={15}/></button>
      <button className={styles.primaryButton} disabled={!options||busy} type="button" onClick={()=>{setDraft(initialInput());setEditing("new");setSelectedId(null);}}><Plus size={15}/>新建安排</button>
    </div>
    {options&&!options.driver.running?<p role="status" className={styles.errorBox}>本地定时服务未运行，请先启动本地服务。{options.driver.error}</p>:options?.driver.error?<p role="status" className={styles.errorBox}>定时检查异常：{options.driver.error}</p>:null}
    {error&&!selected&&!editing?<div role="alert" className={styles.errorBox}>{error}<button className={styles.button} disabled={reading} onClick={()=>void refresh()} type="button">重试</button></div>:null}
    {items===null?<p role="status" className={styles.count}>正在读取…</p>:<>
      {items.length>0?<p className={styles.count}>{filtered&&filtered.length!==items.length?`显示 ${filtered.length} / ${items.length} 项`:`共 ${items.length} 项安排`}</p>:null}
      {!filtered?.length?<div className={styles.emptyCard}>
        <span className={styles.emptyIcon} aria-hidden><Clock3 size={20}/></span>
        <strong>{items.length?"没有匹配的安排":"还没有定时任务"}</strong>
        <p>{items.length?"试试更换关键词或筛选条件":"按模板和周期自动准备视频任务"}</p>
        {!items.length?<button className={styles.primaryButton} disabled={!options||busy} type="button" onClick={()=>{setDraft(initialInput());setEditing("new");setSelectedId(null);}}><Plus size={15}/>新建安排</button>:null}
      </div>:<ul className={styles.list}>{filtered.map(item=><li key={item.id}><button type="button" className={`${styles.row} ${selectedId===item.id?styles.selected:""}`} onClick={()=>{setSelectedId(item.id);setEditing(null);}}><Clock3 size={16}/><span className={styles.rowCopy}><strong>{item.name}</strong><small>{item.trigger.cadence==="daily"?"每日":"一次"} · {item.trigger.timezone} · {time(item.next_due_at)}</small></span><span className={styles.state}>{statuses[item.status]??item.status}</span><ChevronRight size={15}/></button></li>)}</ul>}
    </>}
    <details className={styles.legacyFold} onToggle={event=>{if(event.currentTarget.open&&legacy===null)void listScheduledTasks().then(result=>setLegacy(result.tasks)).catch(cause=>setLegacyError(message(cause)));}}><summary>旧版安排记录</summary>{legacyError?<p role="alert">{legacyError}</p>:legacy?.length?legacy.map(item=><p key={item.id}>{item.task_type} · {item.id}</p>):<p>暂无旧版记录</p>}</details>
    {selected&&!editing?<HomeCardDialog title="定时任务详情" kind="detail" onClose={closeDetail} footer={<><button className={styles.button} disabled={busy} type="button" onClick={()=>{setDraft(editable(selected));setEditing("edit");}}>编辑安排</button><button className={styles.button} disabled={busy} type="button" onClick={()=>void action(()=>pauseAutomation(selected.id,!selected.paused,selected.revision))}>{selected.paused?"重新开启":"暂停安排"}</button></>}><div className={styles.detail}>{error&&!run?<p role="alert" className={styles.errorBox}>{error}</p>:null}<h2>{selected.name}</h2><p>{selected.goal}</p><dl className={styles.facts}><div><dt>状态</dt><dd>{statuses[selected.status]??selected.status}</dd></div><div><dt>模板</dt><dd>{options?.templates.find(t=>t.id===selected.template_id&&t.version===selected.template_version)?.name??selected.template_id} · v{selected.template_version}</dd></div><div><dt>周期</dt><dd>{selected.trigger.cadence==="daily"?"每日":"一次"} · {selected.trigger.timezone}<br/>{selected.trigger.start_local.replace("T"," ")}</dd></div><div><dt>执行窗口</dt><dd>{selected.trigger.window_start?`${selected.trigger.window_start}–${selected.trigger.window_end}`:"不限"}</dd></div><div><dt>来源范围</dt><dd>{selected.source_scope.connector_ids.length} 信息源 · {selected.source_scope.knowledge_ids.length} 知识 · {selected.source_scope.material_asset_ids.length} 素材</dd></div><div><dt>修订</dt><dd>第 {selected.revision} 版</dd></div></dl><h3>执行记录</h3>{runs.length?<ul className={styles.list}>{runs.map(item=><li key={item.id}><button className={styles.row} type="button" onClick={()=>{setRunId(item.id);setPreview(null);}}><span className={styles.rowCopy}><strong>{time(item.due_at)}</strong><small>修订 {item.automation_revision} · {stages[item.stage]??item.stage}</small></span><span className={styles.state}>{statuses[item.state]??item.state}</span><ChevronRight size={14}/></button></li>)}</ul>:<p className={styles.count}>暂无执行记录</p>}</div>
      {run?<HomeCardDialog title="本次执行" kind="detail" onClose={()=>{setRunId(null);setPreview(null);}}><div className={styles.detail}>{error?<p role="alert" className={styles.errorBox}>{error}</p>:null}<h2>{statuses[run.state]??run.state} · {stages[run.stage]??run.stage}</h2><p>触发 {time(run.due_at)} · 修订 {run.automation_revision}</p>{run.reason?<p>{run.reason}</p>:null}{run.repair_action?<p>{run.repair_action}</p>:null}{run.task_id?<Link className={styles.primaryButton} href={`/tasks/${encodeURIComponent(run.task_id)}`}>打开创作任务</Link>:<div className={styles.actions}><button className={styles.button} disabled={busy||selected.paused} type="button" onClick={()=>void action(()=>retryAutomationRun(run.id))}>重试本次输入</button>{run.definition.source_scope.connector_ids.length?<button className={styles.button} disabled={busy||selected.paused} type="button" onClick={()=>{setPreview(null);void action(()=>syncAutomationRunSources(run.id));}}>同步所选信息源</button>:null}<button className={styles.primaryButton} disabled={busy||selected.paused} type="button" onClick={()=>void action(async()=>{setPreview(await previewAutomationRun(run.id));})}>预检本次方案</button></div>}{preview&&!run.task_id?<div className={styles.preview}><h3>本次方案预检</h3><p>{preview.goal}</p><p>{preview.knowledge_references.length} 项知识 · {preview.source_references.length} 条来源 · {preview.approved_asset_count} 条可用素材</p>{preview.blockers.map((blocker,index)=><p key={index}>{blocker.impact} {blocker.repair_action}</p>)}<button className={styles.primaryButton} type="button" disabled={busy||!preview.confirmable||selected.paused} onClick={()=>void action(async()=>{await confirmAutomationRun(run.id,preview.preflight_fingerprint);setPreview(null);})}>确认方案并创建任务</button></div>:null}<details className={styles.diagnostics}><summary>查看引用与确认记录</summary><pre>{JSON.stringify({plan_id:run.plan_id,task_id:run.task_id,job_id:run.job_id,inputs:run.input_snapshot,confirmation:run.confirmation,execution:run.execution},null,2)}</pre></details></div></HomeCardDialog>:null}
    </HomeCardDialog>:null}
    {editing?<HomeCardDialog title={editing==="new"?"新建定时任务":"编辑安排"} kind="config" onClose={()=>{if(!busy)setEditing(null);}} footer={<button type="submit" form="automation-form" className={styles.primaryButton} disabled={busy||!draft.template_id}>{busy?"正在保存…":"保存安排"}</button>}>{error?<p role="alert" className={styles.errorBox}>{error}</p>:null}<form id="automation-form" className={styles.form} onSubmit={event=>{event.preventDefault();void save();}}><label>名称<input required maxLength={120} placeholder="例如：每周产品动态回顾" value={draft.name} onChange={event=>setDraft({...draft,name:event.target.value})}/></label><label>创作目标<textarea required maxLength={2000} placeholder="描述希望自动准备的视频主题与方向" value={draft.goal} onChange={event=>setDraft({...draft,goal:event.target.value})}/></label><label>固定模板版本<AppSelect required value={draft.template_id?`${draft.template_id}|${draft.template_version}`:""} onValueChange={newValue =>{const [id,version]=newValue.split("|");setDraft({...draft,template_id:id,template_version:Number(version)});}}><AppSelectOption value="">请选择模板版本</AppSelectOption>{options?.templates.map(template=><AppSelectOption key={`${template.id}:${template.version}`} value={`${template.id}|${template.version}`}>{template.name} · v{template.version}</AppSelectOption>)}</AppSelect></label><div className={styles.window}><label>触发频率<AppSelect value={draft.trigger.cadence} onValueChange={newValue =>setDraft({...draft,trigger:{...draft.trigger,cadence:newValue as "once"|"daily"}})}><AppSelectOption value="once">一次</AppSelectOption><AppSelectOption value="daily">每日</AppSelectOption></AppSelect></label><label>执行时区<input required list="automation-timezones" value={draft.trigger.timezone} placeholder="搜索城市时区" onChange={event=>setDraft({...draft,trigger:{...draft.trigger,timezone:event.target.value}})}/><datalist id="automation-timezones">{[...new Set([draft.trigger.timezone,...Intl.supportedValuesOf("timeZone")])].map(zone=><option key={zone} value={zone}/>)}</datalist></label></div><label>开始时间<input required type="datetime-local" value={draft.trigger.start_local.slice(0,16)} onChange={event=>setDraft({...draft,trigger:{...draft.trigger,start_local:event.target.value}})}/></label><label className={styles.check}><input type="checkbox" checked={draft.trigger.window_start!==null} onChange={event=>setDraft({...draft,trigger:{...draft.trigger,window_start:event.target.checked?"22:00":null,window_end:event.target.checked?"07:00":null}})}/>限制执行窗口</label>{draft.trigger.window_start!==null?<div className={styles.window}><label>开始<input type="time" required value={draft.trigger.window_start} onChange={event=>setDraft({...draft,trigger:{...draft.trigger,window_start:event.target.value}})}/></label><label>结束<input type="time" required value={draft.trigger.window_end??""} onChange={event=>setDraft({...draft,trigger:{...draft.trigger,window_end:event.target.value}})}/></label></div>:null}{([['connector_ids','信息源',options?.connectors],['knowledge_ids','知识资料',options?.knowledge],['material_asset_ids','素材',options?.materials]] as const).map(([field,label,choices])=><ScopeChoices key={field} label={label} choices={choices ?? []} selected={draft.source_scope[field]} onToggle={id=>toggleScope(field,id)}/>)}</form></HomeCardDialog>:null}
  </section>;
}
