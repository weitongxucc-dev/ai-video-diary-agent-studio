"use client";

import { AppSelect, AppSelectOption } from "@/components/AppSelect";
import Link from "next/link";
import { Search, RefreshCw, X, ChevronLeft, ChevronRight, Clock3, Plus, Lightbulb, Scissors, Film, BarChart3 } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { listScheduledTasks, type ScheduledTask } from "@/lib/api";
import { getAutomationOptions, listAutomations, createAutomation, reviseAutomation, pauseAutomation, listAutomationRuns, retryAutomationRun, previewAutomationRun, confirmAutomationRun, syncAutomationRunSources, type Automation, type AutomationInput, type AutomationOptions, type AutomationPlanPreview, type AutomationRun, type AutomationScope } from "@/lib/automation-api";
import { HomeCardDialog } from "./HomeCardDialog";
import { useWorkspacePage } from "./workbench/context";
import styles from "./ScheduledTasksWorkspace.module.css";

const statuses: Record<string, string> = { active: "已开启", paused: "已暂停", running: "运行中", waiting_review: "待确认", blocked: "受阻", failed: "失败", completed: "已完成", cancelled: "已取消" };
const stages: Record<string, string> = { inputs: "核对输入", trigger: "触发时间", permission: "成员许可", plan: "方案", topic: "选题", script: "文案", make: "制作", narration: "配音", person_render: "人物画面", montage_plan: "故事板", render: "成片", publish: "发布" };
const time = (value: string | null) => value ? new Date(value).toLocaleString("zh-CN", { hour12: false }) : "没有后续触发";

const STARTER_SCENARIOS = [
  { key: "topic", icon: Lightbulb, title: "下周选题研究", desc: "结合近期素材与资料，生成下周可执行选题", cadence: "daily" as const, goal: "整理本周新增资料与素材，生成下周高价值短视频选题与大纲" },
  { key: "cut", icon: Scissors, title: "素材剪成短视频", desc: "把新导入的素材按模板准备 30–60 秒竖屏短片", cadence: "daily" as const, goal: "将近期新导入素材自动精剪为 45 秒竖屏短视频，配清晰字幕" },
  { key: "recap", icon: Film, title: "活动与工作回顾", desc: "汇总现场素材，准备节奏紧凑的回顾短片", cadence: "once" as const, goal: "汇总近期活动与项目现场素材，制作一条 60 秒回顾视频" },
  { key: "review", icon: BarChart3, title: "客户案例整理", desc: "结合访谈与文档资料，准备客户案例短片", cadence: "once" as const, goal: "围绕最新客户访谈与知识文档，制作一条标准客户案例讲解视频" },
] as const;

const WEEKDAYS = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"] as const;
const CALENDAR_HOURS = [8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18] as const;
const SOURCE_CHOICES = [
  { field: "connector_ids", label: "信息源", options: "connectors", href: "/sources", action: "去添加信息源" },
  { field: "knowledge_ids", label: "知识资料", options: "knowledge", href: "/sources", action: "去添加知识资料" },
  { field: "material_asset_ids", label: "素材", options: "materials", href: "/library?mode=manage", action: "去导入素材" },
] as const;

function initialInput(preset?: Partial<Pick<AutomationInput, "name" | "goal">> & { cadence?: "once" | "daily" }): AutomationInput {
  const now = new Date(Date.now() + 5 * 60 * 1000);
  const local = new Date(now.getTime() - now.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
  return {
    name: preset?.name ?? "",
    goal: preset?.goal ?? "",
    template_id: "",
    template_version: 1,
    trigger: { cadence: preset?.cadence ?? "once", timezone: Intl.DateTimeFormat().resolvedOptions().timeZone, start_local: local, window_start: null, window_end: null },
    source_scope: { connector_ids: [], knowledge_ids: [], material_asset_ids: [] },
  };
}
function editable(item: Automation): AutomationInput {
  return { name: item.name, goal: item.goal, template_id: item.template_id, template_version: item.template_version, trigger: { ...item.trigger }, source_scope: { ...item.source_scope } };
}

function sameDay(a: Date, b: Date) {
  return a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
}

function startOfWeek(date: Date) {
  const next = new Date(date.getFullYear(), date.getMonth(), date.getDate());
  next.setDate(next.getDate() - next.getDay());
  return next;
}

function formatGmtOffset() {
  const offsetHours = -new Date().getTimezoneOffset() / 60;
  return `GMT${offsetHours >= 0 ? "+" : ""}${offsetHours}`;
}

function formatCalendarClock(date: Date) {
  return `${String(date.getHours()).padStart(2, "0")}:${String(date.getMinutes()).padStart(2, "0")}`;
}

function ScopeChoices({ label, choices, selected, onToggle, href, action }: {
  label: string; choices: readonly { id: string; label: string }[]; selected: string[]; onToggle: (id: string) => void;
  href: string; action: string;
}) {
  const [query, setQuery] = useState("");
  const matches = choices.filter(choice => choice.label.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()));
  return <fieldset className={styles.scopeChoices}><legend>{label} · 已选 {selected.length} 项</legend>
    {choices.length > 8 ? <input type="search" aria-label={`搜索${label}`} placeholder={`搜索${label}`} value={query} onChange={event => setQuery(event.target.value)} /> : null}
    <div className={styles.scopeList}>{matches.map(choice => <label className={styles.check} key={choice.id}><input type="checkbox" checked={selected.includes(choice.id)} onChange={() => onToggle(choice.id)} /><span>{choice.label}</span></label>)}</div>
    {!choices.length ? <p>当前没有可用项。<Link href={href}>{action}</Link></p>
      : !matches.length ? <p>没有匹配项，已选内容保持不变。</p> : null}
  </fieldset>;
}

function ScheduleCalendar({ items, onSelect }: { items: Automation[]; onSelect: (id: string) => void }) {
  const [mode, setMode] = useState<"day" | "week" | "month">("week");
  const [anchor, setAnchor] = useState(() => new Date());
  const now = new Date();
  const weekStart = useMemo(() => startOfWeek(anchor), [anchor]);
  const weekDays = useMemo(() => Array.from({ length: 7 }, (_, i) => {
    const d = new Date(weekStart);
    d.setDate(weekStart.getDate() + i);
    return d;
  }), [weekStart]);
  const monthDays = useMemo(() => {
    const first = new Date(anchor.getFullYear(), anchor.getMonth(), 1);
    const last = new Date(anchor.getFullYear(), anchor.getMonth() + 1, 0);
    const gridStart = startOfWeek(first);
    const cells = Math.ceil((first.getDay() + last.getDate()) / 7) * 7;
    return Array.from({ length: cells }, (_, i) => {
      const d = new Date(gridStart);
      d.setDate(gridStart.getDate() + i);
      return d;
    });
  }, [anchor]);

  const displayedDays = mode === "day" ? [anchor] : weekDays;
  const heading = mode === "day"
    ? `${anchor.getFullYear()}年${anchor.getMonth() + 1}月${anchor.getDate()}日`
    : mode === "month"
      ? `${anchor.getFullYear()}年${anchor.getMonth() + 1}月`
      : `${weekDays[0].getFullYear()}年${weekDays[0].getMonth() + 1}月${weekDays[0].getDate()}日 – ${weekDays[6].getMonth() !== weekDays[0].getMonth() ? `${weekDays[6].getMonth() + 1}月` : ""}${weekDays[6].getDate()}日`;

  function shift(delta: number) {
    setAnchor(curr => {
      if (mode === "month") return new Date(curr.getFullYear(), curr.getMonth() + delta, 1);
      const next = new Date(curr);
      next.setDate(next.getDate() + (mode === "week" ? 7 : 1) * delta);
      return next;
    });
  }

  const nowHour = now.getHours() + now.getMinutes() / 60;
  const minHour = CALENDAR_HOURS[0];
  const maxHour = CALENDAR_HOURS[CALENDAR_HOURS.length - 1] + 1;
  const nowPercent = nowHour >= minHour && nowHour <= maxHour ? ((nowHour - minHour) / (maxHour - minHour)) * 100 : null;
  const nowLabel = formatCalendarClock(now);

  const eventsByDay = useMemo(() => {
    const map = new Map<string, { item: Automation; due: Date; clock: string | null }[]>();
    for (const item of items) {
      if (!item.next_due_at) continue;
      const dateOnly = /^\d{4}-\d{2}-\d{2}$/.test(item.next_due_at);
      const due = new Date(dateOnly ? `${item.next_due_at}T00:00:00` : item.next_due_at);
      if (Number.isNaN(due.getTime())) continue;
      const key = `${due.getFullYear()}-${due.getMonth()}-${due.getDate()}`;
      const list = map.get(key) ?? [];
      list.push({ item, due, clock: dateOnly ? null : formatCalendarClock(due) });
      map.set(key, list);
    }
    return map;
  }, [items]);

  const dayKey = (d: Date) => `${d.getFullYear()}-${d.getMonth()}-${d.getDate()}`;

  return <section className={styles.calendarPane} aria-label="排期日历">
    <div className={styles.calendarBar}>
      <button type="button" className={styles.todayBtn} onClick={() => setAnchor(new Date())}>今天</button>
      <div className={styles.calendarNav}>
        <button type="button" aria-label="上一周期" onClick={() => shift(-1)}><ChevronLeft size={15} /></button>
        <button type="button" aria-label="下一周期" onClick={() => shift(1)}><ChevronRight size={15} /></button>
      </div>
      <strong className={styles.calendarTitle}>{heading}</strong>
      <div className={styles.viewSwitch} role="group" aria-label="日历视图">
        {([["day", "日"], ["week", "周"], ["month", "月"]] as const).map(([key, label]) => (
          <button key={key} type="button" aria-pressed={mode === key} onClick={() => setMode(key)}>{label}</button>
        ))}
      </div>
    </div>

    {mode === "month" ? <div className={styles.monthGrid}>
      {WEEKDAYS.map(w => <div key={w} className={styles.monthWeekday}>{w}</div>)}
      {monthDays.map(d => {
        const events = eventsByDay.get(dayKey(d)) ?? [];
        const isToday = sameDay(d, now);
        const outside = d.getMonth() !== anchor.getMonth();
        const date = `${d.getFullYear()}年${d.getMonth() + 1}月${d.getDate()}日`;
        return <div key={dayKey(d)} className={styles.monthCell} data-today={isToday || undefined} data-outside={outside || undefined}>
          <span className={styles.monthDate}>{d.getDate()}</span>
          {events.map(({ item, clock }) => (
            <button key={item.id} type="button" className={styles.calendarEvent}
              aria-label={`${item.name}，${date}，${clock ?? "时间待定"}`}
              onClick={() => onSelect(item.id)}>{item.name}</button>
          ))}
        </div>;
      })}
    </div> : <div className={styles.timeGridWrap}>
      <div className={styles.timeGridHeader} style={{ gridTemplateColumns: `58px repeat(${displayedDays.length}, minmax(0, 1fr))` }}>
        <span className={styles.tzLabel}>{formatGmtOffset()}</span>
        {displayedDays.map(d => {
          const isToday = sameDay(d, now);
          return <div key={dayKey(d)} className={styles.dayHead} data-today={isToday || undefined}>
            <span>{WEEKDAYS[d.getDay()]}</span>
            <strong>{d.getDate()}</strong>
          </div>;
        })}
      </div>
      <div className={styles.timeGridBody} style={{ gridTemplateColumns: `58px repeat(${displayedDays.length}, minmax(0, 1fr))` }}>
        <div className={styles.hourColumn}>
          {CALENDAR_HOURS.map(hour => <div key={hour} className={styles.hourLabel}>{String(hour).padStart(2, "0")}:00</div>)}
          {nowPercent !== null ? <span className={styles.nowTimeLabel} style={{ top: `${nowPercent}%` }}>{nowLabel}</span> : null}
        </div>
        {displayedDays.map(d => {
          const isToday = sameDay(d, now);
          const events = eventsByDay.get(dayKey(d)) ?? [];
          return <div key={dayKey(d)} className={styles.dayColumn} data-today={isToday || undefined}>
            {CALENDAR_HOURS.map(hour => <div key={hour} className={styles.hourSlot} />)}
            {isToday && nowPercent !== null ? <div className={styles.nowLine} style={{ top: `${nowPercent}%` }} aria-hidden /> : null}
            {events.map(({ item, due, clock }) => {
              if (clock === null) return null;
              const h = Math.max(minHour, Math.min(maxHour - 0.5, due.getHours() + due.getMinutes() / 60));
              const top = ((h - minHour) / (maxHour - minHour)) * 100;
              return <button key={item.id} type="button" className={styles.timeEvent} style={{ top: `${top}%` }} onClick={() => onSelect(item.id)}>
                <strong>{item.name}</strong>
                <span>{clock}</span>
              </button>;
            })}
          </div>;
        })}
      </div>
    </div>}
  </section>;
}

function TopicReview({ review }: { review: NonNullable<AutomationPlanPreview["topic_review"]> }) {
  return <>
    <h3>待审核选题</h3>
    <ol>
      {review.topics.map(topic => <li key={topic.id}>
        <h4>{topic.title}</h4>
        <p>{topic.angle}</p>
        <p>面向 {topic.audience}</p>
        <ul>{topic.outline.map((part, partIndex) => <li key={partIndex}>{part}</li>)}</ul>
        <p>来源 {review.references.filter(ref => topic.evidence_reference_ids.includes(ref.reference_id))
          .map(ref => ref.title).join("、")}</p>
      </li>)}
    </ol>
  </>;
}

export function ScheduledTasksWorkspace() {
  const active = useWorkspacePage()?.active ?? true;
  const [items, setItems] = useState<Automation[] | null>(null), [options, setOptions] = useState<AutomationOptions | null>(null), [error, setError] = useState("");
  const [reading, setReading] = useState(false), [busy, setBusy] = useState(false), [query, setQuery] = useState(""), [filter, setFilter] = useState("all");
  const [itemsFailed, setItemsFailed] = useState(false), [optionsFailed, setOptionsFailed] = useState(false);
  const [readingOptions, setReadingOptions] = useState(false);
  const [runRead, setRunRead] = useState<{ id: string; status: "reading" | "ready" | "failed"; items: AutomationRun[] } | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null), [runId, setRunId] = useState<string | null>(null);
  const [editing, setEditing] = useState<"new" | "edit" | null>(null), [draft, setDraft] = useState<AutomationInput>(initialInput), [preview, setPreview] = useState<AutomationPlanPreview | null>(null);
  const [legacy, setLegacy] = useState<ScheduledTask[] | null>(null), [legacyError, setLegacyError] = useState("");
  const revision = useRef(0), optionsRevision = useRef(0), runRevision = useRef(0), selectedRef = useRef(selectedId);
  selectedRef.current = selectedId;
  const currentRunRead = runRead?.id === selectedId ? runRead : null;
  const runs = currentRunRead?.items ?? [];
  const selected = items?.find(item => item.id === selectedId) ?? null, run = runs.find(item => item.id === runId) ?? null;
  const optionsUsable = Boolean(options && !optionsFailed);

  // A background tick must not invalidate a slower read of the same resource.
  const inFlight = useRef({ items: false, options: false, runs: false });
  const refreshItems = useCallback(async () => {
    inFlight.current.items = true;
    const current = ++revision.current;
    setReading(true);
    try {
      const list = await listAutomations();
      if (current === revision.current) { setItems(list.items); setItemsFailed(false); }
    } catch {
      if (current === revision.current) setItemsFailed(true);
    } finally {
      if (current === revision.current) { inFlight.current.items = false; setReading(false); }
    }
  }, []);

  const refreshOptions = useCallback(async () => {
    inFlight.current.options = true;
    const current = ++optionsRevision.current;
    setReadingOptions(true);
    try {
      const settings = await getAutomationOptions();
      if (current === optionsRevision.current) { setOptions(settings); setOptionsFailed(false); }
    } catch {
      if (current === optionsRevision.current) setOptionsFailed(true);
    } finally {
      if (current === optionsRevision.current) { inFlight.current.options = false; setReadingOptions(false); }
    }
  }, []);

  const refresh = useCallback(() => {
    void refreshItems();
    void refreshOptions();
  }, [refreshItems, refreshOptions]);

  const readRuns = useCallback(async (id: string) => {
    inFlight.current.runs = true;
    const current = ++runRevision.current;
    setRunRead(read => ({ id, status: "reading", items: read?.id === id ? read.items : [] }));
    try {
      const result = await listAutomationRuns(id);
      if (current === runRevision.current && selectedRef.current === id) {
        setRunRead({ id, status: "ready", items: result.items });
      }
    } catch {
      if (current === runRevision.current && selectedRef.current === id) {
        setRunRead(read => ({ id, status: "failed", items: read?.id === id ? read.items : [] }));
      }
    } finally {
      if (current === runRevision.current) inFlight.current.runs = false;
    }
  }, []);
  useEffect(() => {
    if (!active) return;
    const reads = revision;
    const optionReads = optionsRevision;
    const runReads = runRevision;
    refresh();
    if (selectedRef.current) void readRuns(selectedRef.current);
    const interval = window.setInterval(() => {
      if (document.visibilityState !== "visible") return;
      if (!inFlight.current.items) void refreshItems();
      if (!inFlight.current.options) void refreshOptions();
      if (selectedRef.current && !inFlight.current.runs) void readRuns(selectedRef.current);
    }, 5000);
    return () => {
      window.clearInterval(interval);
      reads.current++;
      optionReads.current++;
      runReads.current++;
    };
  }, [active, refresh, refreshItems, refreshOptions, readRuns]);
  useEffect(() => {
    setRunId(null);
    setPreview(null);
    setRunRead(null);
    if (selectedId) void readRuns(selectedId);
    else runRevision.current++;
  }, [selectedId, readRuns]);
  async function action(operation: () => Promise<unknown>, failure: string) {
    setBusy(true); setError(""); try { await operation(); await refreshItems(); if (selectedRef.current) await readRuns(selectedRef.current); return true; } catch { setError(failure); return false; } finally { setBusy(false); }
  }
  const filtered = items?.filter(item => (filter === "all" || item.status === filter) && (!query.trim() || [item.name, item.goal, item.template_id].some(value => value.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()))));
  const closeDetail = () => { setSelectedId(null); setEditing(null); setRunId(null); setPreview(null); };
  function toggleScope(field: keyof AutomationScope, id: string) { setDraft(current => ({ ...current, source_scope: { ...current.source_scope, [field]: current.source_scope[field].includes(id) ? current.source_scope[field].filter(value => value !== id) : [...current.source_scope[field], id] } })); }
  async function save() {
    const saved = await action(async () => { const item = editing === "edit" && selected ? await reviseAutomation(selected.id, draft, selected.revision) : await createAutomation(draft); setSelectedId(item.id); }, "暂时无法确认安排是否保存。输入仍在，请先重新读取安排。"); if (saved) setEditing(null);
  }
  function openNew(preset?: Partial<Pick<AutomationInput, "name" | "goal">> & { cadence?: "once" | "daily" }) {
    setDraft(initialInput(preset));
    setEditing("new");
    setSelectedId(null);
  }

  return <section className={styles.page} aria-label="定时任务">
    <header className={styles.pageHero}>
      <div>
        <h1>定时任务</h1>
        <p>任务在此电脑上运行，需保持应用打开且电脑处于唤醒状态。</p>
        <p>到期用所选资料在本机准备选题候选；方案、选题、文案、制作与发布逐次确认。</p>
      </div>
      <div className={styles.heroActions}>
        <label className={styles.search}><Search size={15} /><input aria-label="搜索自动化" value={query} placeholder="搜索定时任务" onChange={event => setQuery(event.target.value)} />{query ? <button aria-label="清除搜索" type="button" onClick={() => setQuery("")}><X size={14} /></button> : null}</label>
        <AppSelect aria-label="自动化状态筛选" value={filter} onValueChange={newValue => setFilter(newValue)}><AppSelectOption value="all">全部状态</AppSelectOption>{Object.entries(statuses).filter(([value]) => !["completed", "cancelled"].includes(value)).map(([value, label]) => <AppSelectOption key={value} value={value}>{label}</AppSelectOption>)}</AppSelect>
        <button className={styles.refresh} disabled={reading && readingOptions} type="button" aria-label="刷新自动化" onClick={refresh}><RefreshCw size={15} /></button>
      </div>
    </header>

    {options && !options.driver.running ? <p role="status" className={styles.errorBox}>本地定时服务未运行，请恢复本地服务后重新读取。</p> : options?.driver.error ? <p role="status" className={styles.errorBox}>暂时无法核对自动执行状态，请重新读取选项。</p> : null}
    {itemsFailed ? <div role="alert" className={styles.errorBox}>
      {items === null ? "暂时无法读取定时安排。" : "暂时无法更新定时安排，仍显示上次读取的内容。"}
      <button className={styles.button} disabled={reading} onClick={() => void refreshItems()} type="button">重新读取安排</button>
    </div> : null}
    {optionsFailed && !editing ? <div role="alert" className={styles.errorBox}>
      暂时无法读取模板和来源选项。{!itemsFailed && items && items.length > 0 ? "已有安排仍可查看。" : null}
      <button className={styles.button} disabled={readingOptions} onClick={() => void refreshOptions()} type="button">重新读取选项</button>
    </div> : null}

    <div className={styles.splitBoard}>
      <div className={styles.leftColumn}>
        <div className={styles.columnHeader}>
          <h2>任务列表</h2>
          {items && items.length > 0 ? <span className={styles.columnCount}>{filtered && filtered.length !== items.length ? `显示 ${filtered.length} / ${items.length} 项` : `共 ${items.length} 项安排`}</span> : null}
          {items && items.length > 0 ? <button className={styles.primaryButton} disabled={!optionsUsable || busy} type="button" onClick={() => openNew()}><Plus size={14} />新建安排</button> : null}
        </div>

        {items === null ? itemsFailed ? null : <p role="status" className={styles.count}>正在读取…</p> : !filtered?.length ? <div className={styles.emptyCard}>
          <strong>{items.length ? "没有匹配的安排" : "还没有定时任务"}</strong>
          {!items.length ? <button className={styles.primaryButton} disabled={!optionsUsable || busy} type="button" onClick={() => openNew()}><Plus size={15} />新建安排</button> : <p>试试更换关键词或状态筛选</p>}
        </div> : <ul className={styles.list}>{filtered.map(item => <li key={item.id}><button type="button" className={`${styles.row} ${selectedId === item.id ? styles.selected : ""}`} onClick={() => { setSelectedId(item.id); setEditing(null); }}><Clock3 size={15} /><span className={styles.rowCopy}><strong>{item.name}</strong><small>{item.trigger.cadence === "daily" ? "每日" : "一次"} · {time(item.next_due_at)}</small></span><span className={styles.state}>{statuses[item.status] ?? "状态待核对"}</span><ChevronRight size={14} /></button></li>)}</ul>}

        <div className={styles.scenarioList} aria-label="快捷场景">
          {STARTER_SCENARIOS.map(scene => {
            const Icon = scene.icon;
            return <button key={scene.key} type="button" className={styles.scenarioCard} disabled={!optionsUsable || busy} onClick={() => openNew({ name: scene.title, goal: scene.goal, cadence: scene.cadence })}>
              <span className={styles.scenarioHead}><Icon size={15} aria-hidden /><strong>{scene.title}</strong></span>
              <p>{scene.desc}</p>
            </button>;
          })}
        </div>

        <details className={styles.legacyFold} onToggle={event => {
          if (!event.currentTarget.open || legacy !== null) return;
          setLegacyError("");
          void listScheduledTasks().then(result => setLegacy(result.tasks))
            .catch(() => setLegacyError("暂时无法读取旧版安排。请合上后重新打开。"));
        }}>
          <summary>旧版安排记录</summary>
          <p>旧版安排仅供查看，需新建安排才能按时执行。</p>
          {legacyError ? <p role="alert">{legacyError}</p> : legacy === null ? <p role="status">正在读取旧版安排…</p>
            : legacy.length ? <ul>{legacy.map(item => <li key={item.id}>
              {item.task_type === "material_analysis" ? "素材分析" : item.task_type === "creation_render" ? "成片制作" : "历史安排"}
              {item.not_before_utc ? ` · 原定 ${time(item.not_before_utc)}` : item.trigger_mode === "idle" ? " · 原定闲时执行" : ""}
            </li>)}</ul> : <p>暂无旧版记录</p>}
        </details>
      </div>

      {itemsFailed && items === null ? null : <ScheduleCalendar items={filtered ?? items ?? []} onSelect={id => { setSelectedId(id); setEditing(null); }} />}
    </div>

    {selected && !editing ? <HomeCardDialog title="定时任务详情" kind="detail" onClose={closeDetail} footer={<><button className={styles.button} disabled={busy || !optionsUsable} type="button" onClick={() => { setDraft(editable(selected)); setEditing("edit"); }}>编辑安排</button><button className={styles.button} disabled={busy} type="button" onClick={() => void action(() => pauseAutomation(selected.id, !selected.paused, selected.revision), "暂时无法确认安排是否更新，请先重新读取安排。")}>{selected.paused ? "重新开启" : "暂停安排"}</button></>}><div className={styles.detail}>{error && !run ? <p role="alert" className={styles.errorBox}>{error}</p> : null}<h2>{selected.name}</h2><p>{selected.goal}</p><dl className={styles.facts}><div><dt>状态</dt><dd>{statuses[selected.status] ?? "状态待核对"}</dd></div><div><dt>模板</dt><dd>{options?.templates.find(t => t.id === selected.template_id && t.version === selected.template_version)?.name ?? "模板名称暂不可读取"} · 第{selected.template_version}版</dd></div><div><dt>周期</dt><dd>{selected.trigger.cadence === "daily" ? "每日" : "一次"} · {selected.trigger.timezone}<br />{selected.trigger.start_local.replace("T", " ")}</dd></div><div><dt>执行窗口</dt><dd>{selected.trigger.window_start ? `${selected.trigger.window_start}–${selected.trigger.window_end}` : "不限"}</dd></div><div><dt>来源范围</dt><dd>{selected.source_scope.connector_ids.length} 信息源 · {selected.source_scope.knowledge_ids.length} 知识 · {selected.source_scope.material_asset_ids.length} 素材</dd></div><div><dt>修订</dt><dd>第 {selected.revision} 版，只影响后续运行</dd></div></dl><p className={styles.count}>暂停后不建立新运行；正在执行的媒体单元到既有检查点结束，下一单元等待。</p><h3>执行记录</h3>
      {currentRunRead?.status === "failed" ? <div role="alert" className={styles.errorBox}>
        {runs.length ? "暂时无法更新执行记录，仍显示上次读取的内容。" : "暂时无法读取本安排的执行记录。"}
        <button className={styles.button} type="button" onClick={() => void readRuns(selected.id)}>重新读取执行记录</button>
      </div> : null}
      {runs.length ? <ul className={styles.list}>{runs.map(item => <li key={item.id}><button className={styles.row} type="button" onClick={() => { setRunId(item.id); setPreview(null); }}><span className={styles.rowCopy}><strong>{time(item.due_at)}</strong><small>修订 {item.automation_revision} · {stages[item.stage] ?? "阶段待核对"}</small></span><span className={styles.state}>{statuses[item.state] ?? "状态待核对"}</span><ChevronRight size={14} /></button></li>)}</ul> : currentRunRead?.status === "ready" ? <p className={styles.count}>暂无执行记录</p>
      : currentRunRead?.status === "failed" ? null : <p role="status" className={styles.count}>正在读取执行记录…</p>}</div>
      {run ? <HomeCardDialog title="本次执行" kind="detail" onClose={() => { setRunId(null); setPreview(null); }}>
        <div className={styles.detail}>
          {error ? <p role="alert" className={styles.errorBox}>{error}</p> : null}
          <h2>{statuses[run.state] ?? "状态待核对"} · {stages[run.stage] ?? "阶段待核对"}</h2>
          <p>触发 {time(run.due_at)} · 修订 {run.automation_revision}</p>
          {run.reason ? <p>{run.reason}</p> : null}
          {run.repair_action ? <p>{run.repair_action}</p> : null}
          {run.task_id ? <Link className={styles.primaryButton} href={`/tasks/${encodeURIComponent(run.task_id)}`}>打开创作任务</Link>
            : run.review_available ? <button className={styles.primaryButton} disabled={busy} type="button"
                onClick={() => void action(async () => { setPreview(await previewAutomationRun(run.id)); }, "暂时无法读取本次方案，请重新打开。")}>打开待审核候选</button>
            : run.reason_code === "outside_window" && run.definition.trigger.cadence === "once"
              ? <button className={styles.button} disabled={busy} type="button" onClick={() => {
                  setRunId(null); setPreview(null); setDraft(editable(selected)); setEditing("edit");
                }}>修改安排</button>
              : run.state !== "running" ? <div className={styles.actions}>
                  {!run.review_attempted ? <button className={styles.button} disabled={busy || selected.paused} type="button"
                    onClick={() => void action(() => retryAutomationRun(run.id), "暂时无法确认是否已重试，请先重新读取执行记录。")}>重试本次输入</button> : null}
                  {!run.review_attempted && run.definition.source_scope.connector_ids.length ? <button className={styles.button}
                    disabled={busy || selected.paused} type="button"
                    onClick={() => { setPreview(null); void action(() => syncAutomationRunSources(run.id), "暂时无法确认是否已同步，请先重新读取执行记录。"); }}>同步所选信息源</button> : null}
                  <button className={styles.primaryButton} disabled={busy || selected.paused} type="button"
                    onClick={() => void action(async () => { setPreview(await previewAutomationRun(run.id)); }, "暂时无法读取本次方案，请重新打开。")}>预检本次方案</button>
                </div> : null}
          {preview && !run.task_id ? <div className={styles.preview}>
            {preview.topic_review ? <TopicReview review={preview.topic_review} /> : null}
            <h3>本次方案预检</h3>
            <p>{preview.goal}</p>
            <p>{preview.knowledge_references.length} 项知识 · {preview.source_references.length} 条来源 · {preview.approved_asset_count} 条可用素材</p>
            {preview.blockers.map((blocker, index) => <p key={index}>{blocker.impact} {blocker.repair_action}</p>)}
            <button className={styles.primaryButton} type="button" disabled={busy || !preview.confirmable || selected.paused}
              onClick={() => void action(async () => { await confirmAutomationRun(run.id, preview.preflight_fingerprint); setPreview(null); }, "暂时无法确认是否已创建任务，请先重新读取执行记录。")}>确认方案并创建任务</button>
          </div> : null}
          <details className={styles.diagnostics}>
            <summary>查看引用与确认记录</summary>
            <pre>{JSON.stringify({ plan_id: run.plan_id, task_id: run.task_id, job_id: run.job_id, inputs: run.input_snapshot, confirmation: run.confirmation, execution: run.execution }, null, 2)}</pre>
          </details>
        </div>
      </HomeCardDialog> : null}
    </HomeCardDialog> : null}
    {editing ? <HomeCardDialog title={editing === "new" ? "新建定时任务" : "编辑安排"} kind="config" onClose={() => { if (!busy) setEditing(null); }} footer={<button type="submit" form="automation-form" className={styles.primaryButton} disabled={busy || !optionsUsable || !draft.template_id}>{busy ? "正在保存…" : "保存安排"}</button>}>{error ? <p role="alert" className={styles.errorBox}>{error}</p> : null}
      {optionsFailed ? <div role="alert" className={styles.errorBox}>暂时无法读取模板和来源选项。已填写的内容保留。
        <button className={styles.button} disabled={readingOptions} onClick={() => void refreshOptions()} type="button">重新读取选项</button>
      </div> : null}
      <form id="automation-form" className={styles.form} onSubmit={event => { event.preventDefault(); void save(); }}><label>名称<input required maxLength={120} placeholder="例如：每周产品动态回顾" value={draft.name} onChange={event => setDraft({ ...draft, name: event.target.value })} /></label><label>创作目标<textarea required maxLength={2000} placeholder="描述希望自动准备的视频主题与方向" value={draft.goal} onChange={event => setDraft({ ...draft, goal: event.target.value })} /></label><label>固定模板版本<AppSelect required value={draft.template_id ? `${draft.template_id}|${draft.template_version}` : ""} onValueChange={newValue => { const [id, version] = newValue.split("|"); setDraft({ ...draft, template_id: id, template_version: Number(version) }); }}><AppSelectOption value="">请选择模板版本</AppSelectOption>{options?.templates.map(template => <AppSelectOption key={`${template.id}:${template.version}`} value={`${template.id}|${template.version}`}>{template.name} · v{template.version}</AppSelectOption>)}</AppSelect></label><div className={styles.window}><label>触发频率<AppSelect value={draft.trigger.cadence} onValueChange={newValue => setDraft({ ...draft, trigger: { ...draft.trigger, cadence: newValue as "once" | "daily" } })}><AppSelectOption value="once">一次</AppSelectOption><AppSelectOption value="daily">每日</AppSelectOption></AppSelect></label><label>执行时区<input required list="automation-timezones" value={draft.trigger.timezone} placeholder="搜索城市时区" onChange={event => setDraft({ ...draft, trigger: { ...draft.trigger, timezone: event.target.value } })} /><datalist id="automation-timezones">{[...new Set([draft.trigger.timezone, ...Intl.supportedValuesOf("timeZone")])].map(zone => <option key={zone} value={zone} />)}</datalist></label></div><label>开始时间<input required type="datetime-local" value={draft.trigger.start_local.slice(0, 16)} onChange={event => setDraft({ ...draft, trigger: { ...draft.trigger, start_local: event.target.value } })} /></label><label className={styles.check}><input type="checkbox" checked={draft.trigger.window_start !== null} onChange={event => setDraft({ ...draft, trigger: { ...draft.trigger, window_start: event.target.checked ? "22:00" : null, window_end: event.target.checked ? "07:00" : null } })} />限制执行窗口</label>{draft.trigger.window_start !== null ? <div className={styles.window}><label>开始<input type="time" required value={draft.trigger.window_start} onChange={event => setDraft({ ...draft, trigger: { ...draft.trigger, window_start: event.target.value } })} /></label><label>结束<input type="time" required value={draft.trigger.window_end ?? ""} onChange={event => setDraft({ ...draft, trigger: { ...draft.trigger, window_end: event.target.value } })} /></label></div> : null}{SOURCE_CHOICES.map(({ field, label, options: optionKey, href, action }) => (
      <ScopeChoices key={field} label={label} choices={options?.[optionKey] ?? []}
        selected={draft.source_scope[field]} onToggle={id => toggleScope(field, id)} href={href} action={action} />
    ))}</form></HomeCardDialog> : null}
  </section>;
}
