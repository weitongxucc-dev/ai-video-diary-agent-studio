"use client";

import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { Check, ListChecks } from "lucide-react";
import { confirmCreationTaskTopic, getCreationTaskTopics } from "@/lib/api/creation-tasks";
import { Button } from "../ui/button";
import { cardIdentity, cardText, record } from "./card-fields";

type Owner = {taskId: string; workspaceId: string};
type TopicOption = {id: string; title: string; angle: string; audience: string; outline: string[]; confirmed: boolean};
type TopicCardData = {runId: string; options: TopicOption[]; selectedId: string | null; awaitingChoice: boolean};

export function topicCardData(value: unknown, owner: Owner, sourceRun?: string): TopicCardData | null {
  const data = record(value), task = record(data?.task), run = record(data?.latest_run);
  const runId = sourceRun ?? run?.id;
  if (!data || task?.id !== owner.taskId || task.workspace_id !== owner.workspaceId || !cardIdentity(runId)
    || !Array.isArray(data.candidates)) return null;
  const currentRun = run?.id === runId && run.task_id === task.id && run.workspace_id === task.workspace_id;
  if (!sourceRun && !currentRun) return null;
  const selectedId = data.selected_topic_id;
  if (selectedId !== null && !cardIdentity(selectedId)) return null;
  const options: TopicOption[] = [];
  for (const value of data.candidates) {
    const candidate = record(value);
    if (!candidate || candidate.run_id !== runId) continue;
    const {id, selection_status: status} = candidate;
    const title = cardText(candidate.title, 80), angle = cardText(candidate.angle, 220), audience = cardText(candidate.audience, 160);
    const outline = Array.isArray(candidate.outline) && candidate.outline.length <= 16 ? candidate.outline.map(item => cardText(item, 220)) : null;
    if (!cardIdentity(id) || options.some(option => option.id === id) || !title || !angle || !audience
      || !outline || !outline.every((item): item is string => item !== null)
      || (status !== "unselected" && status !== "confirmed")) return null;
    if ((id === selectedId) !== (status === "confirmed")) return null;
    options.push({id, title, angle, audience, outline, confirmed: status === "confirmed"});
  }
  if (!options.length) return null;
  return {runId, options, selectedId, awaitingChoice: Boolean(currentRun && run?.status === "succeeded"
    && task.stage === "topic" && task.stage_status === "waiting_for_user" && selectedId === null)};
}

function optionContent(options: TopicOption[]) {
  return JSON.stringify(options.map(({id, title, angle, audience, outline}) => ({id, title, angle, audience, outline})));
}

export function AssistantComparisonCard({ data, owner, allowChoice, isCurrent, onAdopted }: {
  data: TopicCardData; owner: Owner; allowChoice: boolean; isCurrent: () => boolean; onAdopted: () => void;
}) {
  const group = useId();
  const receipt = useRef<HTMLDivElement>(null);
  const [choice, setChoice] = useState<string | null>(null);
  const [adopted, setAdopted] = useState<string | null>(null);
  const [status, setStatus] = useState<"checking" | "ready" | "adopting" | "historical" | "unconfirmed">("checking");
  const [notice, setNotice] = useState("");
  const authority = useRef({owner, data, isCurrent, allowChoice});
  authority.current = {owner, data, isCurrent, allowChoice};
  const operation = useRef(false);
  const view = useRef<{ active: boolean } | null>(null);
  const displayedOptions = optionContent(data.options);
  useLayoutEffect(() => {
    const lifetime = {active: true};
    view.current = lifetime;
    return () => { lifetime.active = false; };
  }, [owner.taskId, owner.workspaceId, data.runId, displayedOptions, allowChoice]);

  const reconcile = useCallback(async (stillCurrent: () => boolean) => {
    const {owner, data} = authority.current;
    const current = topicCardData(await getCreationTaskTopics(owner.taskId), owner, data.runId);
    if (!stillCurrent()) return null;
    if (current?.options.some(option => option.confirmed)) {
      setAdopted(current.selectedId); setStatus("historical"); setNotice("");
    } else if (current?.awaitingChoice && optionContent(current.options) === optionContent(data.options)) {
      setStatus("ready"); setNotice("");
      return current;
    } else {
      setStatus("historical"); setNotice("这组选题仅供回看。可以在作品中查看当前选题。");
    }
    return null;
  }, []);

  useEffect(() => {
    if (!allowChoice || !data.awaitingChoice) return;
    let active = true;
    const ownsRead = () => active && authority.current.isCurrent();
    setStatus("checking");
    void reconcile(ownsRead).catch(() => {
      if (ownsRead()) { setStatus("unconfirmed"); setNotice("暂时无法核对这组选题。"); }
    });
    return () => { active = false; };
  }, [allowChoice, data.awaitingChoice, data.runId, displayedOptions, reconcile]);

  useEffect(() => { if (adopted) receipt.current?.focus({preventScroll: true}); }, [adopted]);

  async function submit(topicId?: string) {
    if (operation.current || !authority.current.allowChoice || !isCurrent()) return;
    operation.current = true;
    const lifetime = view.current;
    const ownsRead = () => Boolean(lifetime?.active && authority.current.isCurrent() && authority.current.allowChoice);
    setStatus(topicId ? "adopting" : "checking");
    setNotice("");
    let submitted = false;
    try {
      const current = await reconcile(ownsRead);
      if (!topicId || !current || !ownsRead()) return;
      if (!current.options.some(option => option.id === topicId && !option.confirmed)) return;
      setStatus("adopting");
      submitted = true;
      const response = await confirmCreationTaskTopic(owner.taskId, topicId);
      if (!ownsRead()) return;
      const confirmed = topicCardData(response, owner, data.runId);
      if (confirmed?.selectedId === topicId && confirmed.options.some(option => option.id === topicId && option.confirmed)) {
        setAdopted(topicId); setStatus("historical"); onAdopted();
      } else {
        setNotice("还不能确认是否已采用。请先核对原选择。"); setStatus("unconfirmed");
      }
    } catch {
      if (ownsRead()) {
        setStatus("unconfirmed");
        setNotice(submitted ? "还不能确认是否已采用。请先核对原选择。" : "暂时无法核对这组选题，选择仍保留。");
      }
    } finally { operation.current = false; }
  }

  const adoptedOption = data.options.find(option => option.id === (adopted ?? data.selectedId));
  if (adoptedOption) return <div ref={receipt} tabIndex={-1} role="status" className="assistant-card-receipt" data-assistant-card="comparison">
    <Check aria-hidden="true"/><span>已采用「{adoptedOption.title}」</span>
  </div>;
  const canSelect = allowChoice && data.awaitingChoice && status !== "historical";
  const fields = <div className="assistant-comparison-grid">{data.options.map(option => <label key={option.id}
    className="assistant-comparison-option" data-selected={canSelect && choice === option.id || undefined}>
    <span className="assistant-comparison-title">{canSelect ? <input type="radio" name={group} checked={choice === option.id}
      onChange={() => setChoice(option.id)} disabled={status === "adopting"} aria-label={option.title}/> : null}<strong>{option.title}</strong></span>
    <dl><div><dt>切入点</dt><dd>{option.angle}</dd></div><div><dt>适合观众</dt><dd>{option.audience}</dd></div>
      {option.outline.length ? <div><dt>内容要点</dt><dd>{option.outline.join("、")}</dd></div> : null}</dl>
  </label>)}</div>;
  return <section className="assistant-card assistant-comparison-card" data-assistant-card="comparison" aria-label="选题方案对照">
    <div className="assistant-card-heading"><ListChecks aria-hidden="true"/><div><h3>选题方案对照</h3>
      <p>{canSelect ? "比较切入点与适合的观众，再决定用哪一版。" : "可回看每个方向的切入点与内容要点。"}</p></div></div>
    {canSelect ? <fieldset aria-label="选择一个选题">{fields}</fieldset> : fields}
    {notice ? <p className="assistant-card-meta" role="status">{notice}</p> : null}
    {canSelect ? <div className="assistant-card-actions">
      {status === "unconfirmed" ? <Button className="assistant-card-primary" type="button" onClick={() => void submit()}>核对原选择</Button>
        : <Button className="assistant-card-primary" type="button" disabled={!choice || status !== "ready"}
          onClick={() => void submit(choice ?? undefined)}>{status === "adopting" ? "正在采用…" : "采用所选方案"}</Button>}
    </div> : null}
  </section>;
}
