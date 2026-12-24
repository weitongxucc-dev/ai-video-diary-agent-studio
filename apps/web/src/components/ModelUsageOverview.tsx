"use client";
import { useEffect, useId, useState } from "react";
import Link from "next/link";
import { Plug } from "lucide-react";
import { LLM_PROVIDER_PRESETS } from "@/lib/llm-providers";
import { CreationPlanApiError, creationPlanRequest } from "@/lib/api/creation-transport";
import { taskTurnDiagnosticHref } from "./creation-task/task-turn-diagnostic-location";

type Tokens = Partial<Record<"totalTokens" | "input" | "output" | "cacheRead" | "cacheWrite", number>>;
type Group = {key: string | null; attempts: number; measured: number; succeeded: number; historical_turns: number;
  latency_samples: number; latency_sum_ms: number; tokens: Tokens; historical_tokens: Tokens};
type AttemptBudget = {currency: string; limit_micros: number; reserved_micros: number;
  accounted_micros: number | null; inconsistent: boolean};
type Attempt = {id: string | null; sequence: number; turn_id: string; day: string; provider: string | null; model: string | null;
  conversation: string; task: string | null; status?: string; response_model?: string | null; provider_usage: Tokens | null;
  connection?: string | null; http_status?: number | null; first_text_ms: number | null; latency_ms: number | null; retry_of?: string | null; estimated_usd?: number | null;
  budget?: AttemptBudget;
  production_interruption?: {job_id: string; version: number | null};
  task_conversation?: boolean; turn_status?: string | null; diagnostic_only?: boolean; diagnostic_reasons?: DiagnosticReason[]};
type Report = {groups: Group[]; details: Attempt[]; count: number};
const axes = {day:"日期",model:"模型",provider:"服务商",connection:"连接",conversation:"对话",task:"作品"};
const diagnosticReasons = {
  reply_only: "仅回复文字，未启动制作",
  tool_rejected: "工具拒绝",
  tool_failed: "工具调用失败",
  provider_error: "模型服务失败",
  timeout: "运行超时",
  production_failed: "原回执显示制作失败",
  production_interrupted: "本次制作曾中断",
  production_recovered: "原制作中断后已交付",
  failure_unknown: "回合失败，原因未知",
  output_not_checked: "原对话尚无完整的助手抽查结论",
};
type DiagnosticReason = keyof typeof diagnosticReasons;
const turnStates: Record<string, string> = {completed:"已结束", failed:"未完成", stopped:"已停止", running:"运行中"};
const states: Record<string,string> = {succeeded:"成功",failed:"失败",interrupted:"已中断",unknown:"结果未知"};
const number = (value: number | undefined | null) => value == null ? "未提供" : value.toLocaleString("zh-CN");
const day = (time: number) => new Date(time).toISOString().slice(0,10);

function budgetAmount(micros: number, currency: string) {
  if (!Number.isSafeInteger(micros) || micros < 0 || !/^[A-Z]{3}$/.test(currency)) return "待核对";
  const remainder = micros % 1_000_000;
  const units = (micros - remainder) / 1_000_000;
  const fraction = remainder ? `.${String(remainder).padStart(6, "0").replace(/0+$/, "")}` : "";
  return `${number(units)}${fraction} ${currency}`;
}

function budgetSummary(budget: AttemptBudget) {
  const limit = budgetAmount(budget.limit_micros, budget.currency);
  const occupancy = budget.inconsistent ? "本次预算占用待核对"
    : budget.accounted_micros === null ? `本次未结清预留 ${budgetAmount(budget.reserved_micros, budget.currency)}`
    : `本次预算占用上界 ${budgetAmount(budget.accounted_micros, budget.currency)}`;
  return ` · 调用时目标上限 ${limit} · ${occupancy}`;
}

function connectionName(key?: string | null) {
  if (!key) return "未记录连接";
  const match = /^(default|extra):([a-z0-9_-]+):[a-f0-9]{20}$/.exec(key);
  if (!match) return "未区分连接";
  const provider = LLM_PROVIDER_PRESETS.find(item => item.id === match[2]);
  const source = match[1] === "default" ? "默认连接" : "额外连接";
  return provider ? `${source} · ${provider.label}` : source;
}

// The same service may have used different endpoints during the selected period.
function connectionLabels(groups: Group[]) {
  const names = new Map<string, (string | null)[]>();
  for (const {key} of groups) {
    const name = connectionName(key);
    const keys = names.get(name) ?? [];
    keys.push(key);
    names.set(name, keys);
  }
  const labels = new Map<string | null, string>();
  for (const [name, keys] of names) {
    keys.sort().forEach((key, i) => labels.set(key, keys.length > 1 ? `${name}（${i + 1}）` : name));
  }
  return labels;
}

type ConversationCost = { records: number; estimated_records: number; estimated_usd: number | null };

export function ConversationUsage({conversationId}: {conversationId: string}) {
  const [retry, setRetry] = useState(0);
  const [result, setResult] = useState<ConversationCost | "access" | "read" | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    const {signal} = controller;
    setResult(null);
    void creationPlanRequest<ConversationCost>(`/api/assistant/conversations/${encodeURIComponent(conversationId)}/usage`, {signal})
      .then(value => { if (!signal.aborted) setResult(value); })
      .catch(error => {
        if (!signal.aborted) setResult(error instanceof CreationPlanApiError && [401, 403, 404].includes(error.status) ? "access" : "read");
      });
    return () => controller.abort();
  }, [conversationId, retry]);
  if (!result) return <p role="status">正在读取这段对话的用量…</p>;
  if (result === "access") return <p role="alert">无法查看这段对话的用量。请确认当前账号有权访问。</p>;
  if (result === "read") return <div role="alert"><p>暂时无法读取对话用量。</p>
    <button type="button" onClick={() => setRetry(value => value + 1)}>重新读取</button></div>;
  if (!result.records) return <p>这段对话还没有用量记录。</p>;
  const partial = result.estimated_records < result.records;
  const amount = result.estimated_usd;
  return <div>
    <p>本对话共 {number(result.records)} 条用量记录</p>
    {amount === null ? <p>暂时没有可用于估算费用的价格信息。</p> : <>
      <p><strong>{partial ? "部分费用估算" : "累计费用估算"}　{amount < 0.000001 ? "不足 0.000001" : amount.toLocaleString("zh-CN", {maximumFractionDigits: 6})} 美元</strong></p>
      {partial && <p>仅 {number(result.estimated_records)} 条记录有价格信息，其余费用尚不清楚。</p>}
      <p>按模型价格估算，实际费用以服务商账单为准。</p>
    </>}
    <p>压缩后仍保留之前的用量记录，累计费用与当前剩余容量分开计算。</p>
  </div>;
}

export function ModelUsageOverview() {
  const reasonId = useId();
  const [start,setStart] = useState(()=>day(Date.now()-6*86400000));
  const [end,setEnd] = useState(()=>day(Date.now()));
  const [axis,setAxis] = useState<keyof typeof axes>("day");
  const [reason,setReason] = useState<DiagnosticReason | "">("");
  const [selected,setSelected] = useState<string | null>(null);
  const [offset,setOffset] = useState(0);
  const [retry,setRetry] = useState(0);
  const [report,setReport] = useState<Report | null>(null);
  const [error,setError] = useState<"access" | "read" | null>(null);
  const invalidDates = start && end && (end < start || Date.parse(end) - Date.parse(start) > 92 * 86400000);
  useEffect(()=>{
    const controller = new AbortController();
    setReport(null); setError(null);
    const params = new URLSearchParams({start,end,group_by:axis,offset:String(offset)});
    if(selected !== null) params.set("selected",selected);
    if(reason) params.set("failure_reason",reason);
    if(start && end && !invalidDates) void creationPlanRequest<Report>(`/api/assistant/usage?${params}`,{signal:controller.signal})
      .then(value=>{if(!controller.signal.aborted) setReport(value);})
      .catch(cause=>{
        if (controller.signal.aborted) return;
        setError(cause instanceof CreationPlanApiError && [401, 403].includes(cause.status) ? "access" : "read");
      });
    return ()=>controller.abort();
  },[start,end,axis,reason,selected,offset,retry,invalidDates]);
  function resetFilters() {setSelected(null);setOffset(0);}
  const labels = axis === "connection" && report ? connectionLabels(report.groups) : null;
  return <section aria-label="模型用量总览">
    <h3>模型用量总览</h3>
    <label>轮次开始日期（UTC）<input type="date" value={start} onChange={e=>{resetFilters();setStart(e.target.value);}}/></label>
    <label>截至日期（UTC）<input type="date" value={end} onChange={e=>{resetFilters();setEnd(e.target.value);}}/></label>
    <label>汇总方式<select value={axis} onChange={e=>{resetFilters();setAxis(e.target.value as keyof typeof axes);}}>
      {Object.entries(axes).map(([key,label])=><option key={key} value={key}>{label}</option>)}
    </select></label>
    <label htmlFor={reasonId}>诊断筛选</label>
    <select id={reasonId} value={reason} onChange={e=>{setOffset(0);setReason(e.target.value as DiagnosticReason | "");}}>
      <option value="">全部记录</option>
      {Object.entries(diagnosticReasons).map(([key,label])=><option key={key} value={key}>{label}</option>)}
    </select>
    {reason === "reply_only" && <p>包含普通问答。模型回复成功不代表已启动制作。</p>}
    {invalidDates ? <p role="alert">请选择先后顺序正确、最多 93 天的日期范围。</p>
      : error ? <p role="alert">{error === "access"
        ? <>当前身份无法查看用量。<Link href="/settings?section=creators">核对账号与工作区</Link></>
        : "暂时无法读取这段时间的用量，请稍后重试。"} <button onClick={()=>setRetry(v=>v+1)}>重新读取</button></p>
      : !report ? <p role="status">{start && end ? "正在读取用量…" : "请选择起止日期。"}</p>
      : !report.groups.length ? <p>{reason ? "没有符合条件的轮次。" : "这个日期范围没有用量记录。"}</p> : <>
      <ul>{report.groups.map(g=><li key={g.key ?? ""}><button aria-pressed={selected === (g.key ?? "")} onClick={()=>{setOffset(0);setSelected(g.key ?? "");}}>
          {labels ? <><Plug size={14} aria-hidden="true"/>{labels.get(g.key)}</> : g.key ?? "未归属"}
        </button>
        <p>成功 {g.succeeded}/{g.attempts} 次 · 有用量 {g.measured}/{g.attempts} 次 · 缺数 {g.attempts-g.measured} 次 · 已知总 Token {number(g.tokens.totalTokens)}</p>
        <p>平均耗时 {g.latency_samples ? number(Math.round(g.latency_sum_ms/g.latency_samples))+" ms" : "未提供"}（{g.latency_samples} 个样本）
          {g.historical_turns > 0 && ` · 历史合计 ${g.historical_turns} 轮，${number(g.historical_tokens.totalTokens)} Token`}</p>
      </li>)}</ul>
      <h4>调用明细</h4>
      {selected !== null && <button onClick={resetFilters}>显示全部</button>}
      <ol start={offset+1}>{report.details.map(row=><li key={row.id ?? row.turn_id}><details>
        <summary>{row.day} · {row.model ?? "模型未知"} · 第 {row.sequence} 轮 · {row.id ? `模型请求${states[row.status ?? "unknown"]}` : row.diagnostic_only ? "无模型请求记录" : "历史轮次合计"} · {number(row.provider_usage?.totalTokens)} Token</summary>
        <p>服务商 {row.provider ?? "未提供"} · 响应声明模型 {row.response_model ?? "未提供"}</p>
        <p>连接 {labels?.get(row.connection ?? null) ?? connectionName(row.connection)}</p>
        <p>输入 {number(row.provider_usage?.input)} · 输出 {number(row.provider_usage?.output)} · 缓存读取 {number(row.provider_usage?.cacheRead)} · 缓存写入 {number(row.provider_usage?.cacheWrite)}</p>
        <p>首段文字 {number(row.first_text_ms)} ms · 耗时 {number(row.latency_ms)} ms · 价目估算 {row.estimated_usd == null ? "未提供" : row.estimated_usd+" USD"} · 账单实收未提供{row.budget ? budgetSummary(row.budget) : null}</p>
        {row.turn_status && <p>回合{turnStates[row.turn_status] ?? "状态未知"}{row.diagnostic_reasons?.map(reason => ` · ${diagnosticReasons[reason]}`)}</p>}
        {row.production_interruption && <p>{row.production_interruption.version != null
          ? `恢复后交付第 ${row.production_interruption.version} 版` : "尚未核实这次制作的交付版本"}</p>}
        <details><summary>查看技术诊断</summary>
        <p>HTTP 状态 {row.http_status ?? "未提供"}</p>
        {row.production_interruption && <p>原制作作业 {row.production_interruption.job_id}</p>}
        <p>对话 {row.conversation} · 作品 {row.task ?? "未归属"} · 轮次 {row.turn_id}{row.id && ` · 尝试 ${row.id}`}{row.retry_of && ` · 重试来源 ${row.retry_of}`}</p>
        </details>
        {row.task && row.task_conversation && <Link prefetch={false} href={taskTurnDiagnosticHref(row.task, row.conversation, row.turn_id)}>打开原作品的第 {row.sequence} 轮</Link>}
      </details></li>)}</ol>
      {offset>0 && <button onClick={()=>setOffset(offset-25)}>上一页</button>}
      {offset+25<report.count && <button onClick={()=>setOffset(offset+25)}>下一页</button>}
    </>}
  </section>;
}
