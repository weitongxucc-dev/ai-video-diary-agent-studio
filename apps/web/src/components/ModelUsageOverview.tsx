"use client";
import { useEffect, useState } from "react";
import { creationPlanRequest } from "@/lib/api/creation-transport";

type Tokens = Partial<Record<"totalTokens" | "input" | "output" | "cacheRead" | "cacheWrite", number>>;
type Group = {key: string | null; attempts: number; measured: number; succeeded: number; historical_turns: number;
  latency_samples: number; latency_sum_ms: number; tokens: Tokens; historical_tokens: Tokens};
type Attempt = {id: string | null; sequence: number; turn_id: string; day: string; provider: string | null; model: string | null;
  conversation: string; task: string | null; status?: string; response_model?: string | null; provider_usage: Tokens | null;
  connection?: string | null; http_status?: number | null; first_text_ms: number | null; latency_ms: number | null; retry_of?: string | null; estimated_usd?: number | null};
type Report = {groups: Group[]; details: Attempt[]; count: number};
const axes = {day:"日期",model:"模型",provider:"服务商",connection:"连接",conversation:"对话",task:"作品"};
const states: Record<string,string> = {succeeded:"成功",failed:"失败",interrupted:"已中断",unknown:"结果未知"};
const number = (value: number | undefined | null) => value == null ? "未提供" : value.toLocaleString("zh-CN");
const day = (time: number) => new Date(time).toISOString().slice(0,10);

export function ModelUsageOverview() {
  const [start,setStart] = useState(()=>day(Date.now()-6*86400000));
  const [end,setEnd] = useState(()=>day(Date.now()));
  const [axis,setAxis] = useState<keyof typeof axes>("day");
  const [selected,setSelected] = useState<string | null>(null);
  const [offset,setOffset] = useState(0);
  const [retry,setRetry] = useState(0);
  const [report,setReport] = useState<Report | null>(null);
  const [error,setError] = useState("");
  useEffect(()=>{
    const controller = new AbortController();
    setReport(null); setError("");
    const params = new URLSearchParams({start,end,group_by:axis,offset:String(offset)});
    if(selected !== null) params.set("selected",selected);
    if(start && end) void creationPlanRequest<Report>(`/api/assistant/usage?${params}`,{signal:controller.signal})
      .then(value=>{if(!controller.signal.aborted) setReport(value);})
      .catch(cause=>{if(!controller.signal.aborted) setError(cause instanceof Error ? cause.message : "读取用量失败");});
    return ()=>controller.abort();
  },[start,end,axis,selected,offset,retry]);
  function resetFilters() {setSelected(null);setOffset(0);}
  return <section aria-label="模型用量总览">
    <h3>模型用量总览</h3>
    <label>轮次开始日期（UTC）<input type="date" value={start} onChange={e=>{resetFilters();setStart(e.target.value);}}/></label>
    <label>截至日期（UTC）<input type="date" value={end} onChange={e=>{resetFilters();setEnd(e.target.value);}}/></label>
    <label>汇总方式<select value={axis} onChange={e=>{resetFilters();setAxis(e.target.value as keyof typeof axes);}}>
      {Object.entries(axes).map(([key,label])=><option key={key} value={key}>{label}</option>)}
    </select></label>
    {error ? <p role="alert">{error} <button onClick={()=>setRetry(v=>v+1)}>重新读取</button></p>
      : !report ? <p role="status">{start && end ? "正在读取用量…" : "请选择起止日期。"}</p>
      : !report.groups.length ? <p>这个日期范围没有用量记录。</p> : <>
      <ul>{report.groups.map(g=><li key={g.key ?? ""}><button aria-pressed={selected === (g.key ?? "")} onClick={()=>{setOffset(0);setSelected(g.key ?? "");}}>{g.key ?? "未归属"}</button>
        <p>成功 {g.succeeded}/{g.attempts} 次 · 有用量 {g.measured}/{g.attempts} 次 · 缺数 {g.attempts-g.measured} 次 · 已知总 Token {number(g.tokens.totalTokens)}</p>
        <p>平均耗时 {g.latency_samples ? number(Math.round(g.latency_sum_ms/g.latency_samples))+" ms" : "未提供"}（{g.latency_samples} 个样本）
          {g.historical_turns > 0 && ` · 历史合计 ${g.historical_turns} 轮，${number(g.historical_tokens.totalTokens)} Token`}</p>
      </li>)}</ul>
      <h4>调用明细</h4>
      {selected !== null && <button onClick={resetFilters}>显示全部</button>}
      <ol start={offset+1}>{report.details.map(row=><li key={row.id ?? row.turn_id}><details>
        <summary>{row.day} · {row.model ?? "模型未知"} · 第 {row.sequence} 轮 · {row.id ? states[row.status ?? "unknown"] : "历史轮次合计"} · {number(row.provider_usage?.totalTokens)} Token</summary>
        <p>服务商 {row.provider ?? "未提供"} · 响应声明模型 {row.response_model ?? "未提供"}</p>
        <p>连接 {row.connection ?? "未提供"} · HTTP 状态 {row.http_status ?? "未提供"}</p>
        <p>输入 {number(row.provider_usage?.input)} · 输出 {number(row.provider_usage?.output)} · 缓存读取 {number(row.provider_usage?.cacheRead)} · 缓存写入 {number(row.provider_usage?.cacheWrite)}</p>
        <p>首段文字 {number(row.first_text_ms)} ms · 耗时 {number(row.latency_ms)} ms · 价目估算 {row.estimated_usd == null ? "未提供" : row.estimated_usd+" USD"} · 账单实收未提供</p>
        <p>对话 {row.conversation} · 作品 {row.task ?? "未归属"} · 轮次 {row.turn_id}{row.id && ` · 尝试 ${row.id}`}{row.retry_of && ` · 重试来源 ${row.retry_of}`}</p>
      </details></li>)}</ol>
      {offset>0 && <button onClick={()=>setOffset(offset-25)}>上一页</button>}
      {offset+25<report.count && <button onClick={()=>setOffset(offset+25)}>下一页</button>}
    </>}
  </section>;
}
