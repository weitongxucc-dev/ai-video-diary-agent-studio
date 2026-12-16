"use client";

import { useEffect, useRef, useState } from "react";
import type { CreationPlanPreview, CreationRequest } from "@/lib/types";
import { ApiRequestError } from "@/lib/api/transport";
import { confirmCreationRequestWindow, getCreationRequest, getCreationRequestItems, prepareCreationRequestWindow, replanCreationRequestWindow, updateCreationRequest, type CreationRequestItems, type DeliveryGoal } from "@/lib/creation-request-api";
import { listPersonProfiles, listVoiceProfiles, MediaProfilesApiError, type PersonProfile, type VoiceProfile } from "@/lib/media-profiles-api";
import { AppSelect, AppSelectOption } from "./AppSelect";
import { creationTaskShortStatus } from "@/lib/creation-task-status";
import { BilingualDeliveryControls, type VoiceChoice } from "./creation-task/BilingualDeliveryControls";
import { WorkSourceImport } from "./creation-task/WorkSourceImport";
import { WorkMaterialImport } from "./creation-task/WorkMaterialImport";
import { WorkMaterialReview } from "./creation-task/WorkMaterialReview";
import { DeviceProductionStatus } from "./DeviceProductionStatus";
import { PreflightFacts } from "./CreateProductionTaskForm";
import { AssistantFailureMessage } from "./AssistantConversationPanel";
import ui from "./CreationRequestPanel.module.css";

const relations = [
  { value: "different_topics", label: "不同主题" },
  { value: "variants", label: "同主题不同版本" },
  { value: "series", label: "系列分集" },
] as const;
const profileKey = (profile: { id: string; version: string }) => JSON.stringify([profile.id, profile.version]);
type ProfileField = "selected_voice" | "selected_person";
const profileLabels = { selected_voice: "声音", selected_person: "人物" };
const voiceLanguages = { zh: "中文", en: "英文", "zh-en": "中英混合" };
const requestStates = { awaiting_clarification: "需要补充条件", awaiting_plan: "待规划", awaiting_confirmation: "方案待确认", active: "已建立任务" };
const taskStates = { created: "待开始", running: "处理中", waiting_for_user: "等待确认", completed: "已完成", failed: "需要处理" };

const mutationFeedback = {
  update: "暂时无法确认制作要求是否已保存。请先刷新当前状态。",
  prepare: "暂时无法确认本组方案是否已核对。请先刷新当前状态。",
  confirm: "暂时无法确认本组任务是否已创建。请先刷新当前状态。",
};

function requestConflict(cause: unknown) {
  return cause instanceof ApiRequestError && cause.status === 409;
}

function profileListFeedback(cause: unknown, field: ProfileField) {
  const label = profileLabels[field];
  if (cause instanceof MediaProfilesApiError && cause.status === 401) return `请先登录，再读取${label}。`;
  if (cause instanceof MediaProfilesApiError && cause.status === 403) return `当前账号无法查看${label}。`;
  return `${label}暂时读取失败，请重新读取。`;
}


function goalForProfileChange(plan: CreationPlanPreview, defaults: CreationRequest["requirements"], field: ProfileField): DeliveryGoal {
  const requirements: DeliveryGoal["requirements"] = {};
  if (plan.language !== defaults.language) requirements.language = plan.language;
  if (plan.aspect_ratio !== defaults.aspect_ratio) requirements.aspect_ratio = plan.aspect_ratio;
  if (plan.duration_target_seconds !== defaults.duration_target_seconds) requirements.duration_target_seconds = plan.duration_target_seconds;
  if (plan.presenter_share_target !== undefined && plan.presenter_share_target !== defaults.presenter_share_target) {
    requirements.presenter_share_target = plan.presenter_share_target;
  }
  if (plan.lipsync_quality !== undefined && plan.lipsync_quality !== defaults.lipsync_quality) requirements.lipsync_quality = plan.lipsync_quality;
  const preservedField = field === "selected_voice" ? "selected_person" : "selected_voice";
  const profile = plan[preservedField];
  const defaultProfile = defaults[preservedField];
  if (profile !== undefined && (profile?.profile_id !== defaultProfile?.profile_id || profile?.version !== defaultProfile?.version)) {
    requirements[preservedField] = profile ? { profile_id: profile.profile_id, version: profile.version } : null;
  }
  return { goal: plan.goal, name: plan.name, ...(Object.keys(requirements).length ? { requirements } : {}) };
}

export function CreationRequestPanel({ requestId, scopeKey, isCurrentScope, goalsDraft = "", onGoalsDraftChange }: {
  requestId: string; scopeKey: string; isCurrentScope: () => boolean; goalsDraft?: string; onGoalsDraftChange?: (text: string) => void;
}) {
  const identity = `${scopeKey}:${requestId}`;
  const currentIdentity = useRef(identity);
  currentIdentity.current = identity;
  const scopeCheck = useRef(isCurrentScope);
  scopeCheck.current = isCurrentScope;
  const sequence = useRef(0);
  const [loaded, setLoaded] = useState<{ identity: string; value: CreationRequest } | null>(null);
  const value = loaded?.identity === identity ? loaded.value : null;
  const [items, setItems] = useState<CreationRequestItems | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [goalsText, setGoalsText] = useState(goalsDraft);
  const [voices, setVoices] = useState<{ identity: string; items: VoiceProfile[]; loading: boolean; error: string | null } | null>(null);
  const [voiceSelection, setVoiceSelection] = useState("");
  const [voiceRead, setVoiceRead] = useState(0);
  const [people, setPeople] = useState<{ identity: string; items: PersonProfile[]; loading: boolean; error: string | null } | null>(null);
  const [personSelection, setPersonSelection] = useState("");
  const [personRead, setPersonRead] = useState(0);
  const [changedMaterialPlan, setChangedMaterialPlan] = useState<string | null>(null);
  const [recheckGoals, setRecheckGoals] = useState<{ identity: string; revision: number; goals: DeliveryGoal[]; field: ProfileField } | null>(null);
  function changeGoals(text: string) { setGoalsText(text); onGoalsDraftChange?.(text); }

  async function load() {
    if (!scopeCheck.current()) return;
    const operation = ++sequence.current;
    const current = () => operation === sequence.current && identity === currentIdentity.current && scopeCheck.current();
    setPending(true); setError(null);
    let readGoal = false;
    try {
      const next = await getCreationRequest(requestId);
      if (!current()) return;
      readGoal = true;
      setLoaded({ identity, value: next });
      const page = await getCreationRequestItems(requestId);
      if (current()) setItems(page);
    } catch {
      if (current()) setError(readGoal ? "创作目标已读取，暂时看不到已创建的任务。请刷新当前状态。"
        : "暂时无法读取创作目标，请刷新当前状态。");
    } finally { if (current()) setPending(false); }
  }
  useEffect(() => {
    setLoaded(null); setItems(null); setGoalsText(goalsDraft); setVoices(null); setVoiceSelection(""); setPeople(null); setPersonSelection(""); setRecheckGoals(null); setChangedMaterialPlan(null);
    void load();
    return () => { sequence.current += 1; };
  }, [identity]);

  async function mutate(kind: keyof typeof mutationFeedback, action: () => Promise<CreationRequest>, clearGoals = false) {
    if (pending || !value || !scopeCheck.current()) return;
    const operation = ++sequence.current;
    const current = () => operation === sequence.current && identity === currentIdentity.current && scopeCheck.current();
    setPending(true); setError(null);
    let saved = false;
    try {
      const next = await action();
      if (!current()) return;
      saved = true;
      setLoaded({ identity, value: next });
      if (clearGoals) changeGoals("");
      const page = await getCreationRequestItems(requestId);
      if (current()) setItems(page);
    } catch (cause) {
      if (current()) setError(saved ? "已收到这次操作的结果，暂时看不到已创建的任务。请刷新当前状态。"
        : requestConflict(cause) ? "当前创作目标或方案有冲突。请刷新当前状态后再操作。"
          : mutationFeedback[kind]);
    } finally { if (current()) setPending(false); }
  }
  async function readPage(after: number) {
    if (pending || !scopeCheck.current()) return;
    const operation = ++sequence.current;
    const current = () => operation === sequence.current && identity === currentIdentity.current && scopeCheck.current();
    setPending(true); setError(null);
    try { const page = await getCreationRequestItems(requestId, after); if (current()) setItems(page); }
    catch { if (current()) setError("暂时无法读取这组任务，请重新查看。"); }
    finally { if (current()) setPending(false); }
  }

  const window = value?.current_window;
  const materialPlanKey = `${identity}:${value?.revision}:${window?.id}`;
  const needsMaterialRecheck = changedMaterialPlan === materialPlanKey;
  const canChooseVoice = window?.status === "proposed" && value?.confirmed_count === 0;
  const canChoosePerson = canChooseVoice && ((value?.requirements.presenter_share_target ?? 0) > 0 ||
    window?.entries.some(entry => (entry.plan?.presenter_share_target ?? 0) > 0));
  const boundVoice = value?.requirements.selected_voice;
  const boundPerson = value?.requirements.selected_person;
  const boundVoiceKey = boundVoice ? profileKey({ id: boundVoice.profile_id, version: boundVoice.version }) : "";
  const boundPersonKey = boundPerson ? profileKey({ id: boundPerson.profile_id, version: boundPerson.version }) : "";
  useEffect(() => {
    if (!canChooseVoice || !scopeCheck.current()) return;
    let active = true;
    const current = () => active && identity === currentIdentity.current && scopeCheck.current();
    setVoices({ identity, items: [], loading: true, error: null }); setVoiceSelection("");
    void listVoiceProfiles().then(result => {
      if (!current()) return;
      const items = result.items.filter(voice => voice.runnable);
      setVoices({ identity, items, loading: false, error: null });
      setVoiceSelection(items.some(voice => profileKey(voice) === boundVoiceKey) ? boundVoiceKey : "");
    }).catch(cause => {
      if (current()) setVoices({ identity, items: [], loading: false, error: profileListFeedback(cause, "selected_voice") });
    });
    return () => { active = false; };
  }, [identity, canChooseVoice, boundVoiceKey, voiceRead]);
  useEffect(() => {
    if (!canChoosePerson || !scopeCheck.current()) return;
    let active = true;
    const current = () => active && identity === currentIdentity.current && scopeCheck.current();
    setPeople({ identity, items: [], loading: true, error: null });
    setPersonSelection("");
    void listPersonProfiles().then(result => {
      if (!current()) return;
      const items = result.items.filter(person => person.runnable && person.body_reference_available);
      setPeople({ identity, items, loading: false, error: null });
      setPersonSelection(items.some(person => profileKey(person) === boundPersonKey) ? boundPersonKey : "");
    }).catch(cause => {
      if (current()) setPeople({ identity, items: [], loading: false, error: profileListFeedback(cause, "selected_person") });
    });
    return () => { active = false; };
  }, [identity, canChoosePerson, boundPersonKey, personRead]);
  const voiceChoices = voices?.identity === identity ? voices : null;
  const personChoices = people?.identity === identity ? people : null;
  const chosenVoice = voiceChoices?.items.find(voice => profileKey(voice) === voiceSelection);
  const chosenPerson = personChoices?.items.find(person => profileKey(person) === personSelection);
  const retry = recheckGoals?.identity === identity && recheckGoals.revision === value?.revision ? recheckGoals : null;

  async function saveProfileAndRecheck(field: ProfileField, profile: VoiceProfile | PersonProfile | undefined) {
    if (pending || !value || !window || !canChooseVoice || !profile || !scopeCheck.current() || window.entries.some(entry => !entry.plan)) return;
    const goals = window.entries.map(entry => goalForProfileChange(entry.plan!, value.requirements, field));
    const operation = ++sequence.current;
    const current = () => operation === sequence.current && identity === currentIdentity.current && scopeCheck.current();
    setPending(true); setError(null);
    let saved = false; let prepared = false;
    try {
      const updated = await updateCreationRequest(requestId, {
        expected_revision: value.revision, output_relation: value.output_relation,
        requirements: { ...value.requirements, [field]: { profile_id: profile.id, version: profile.version } },
      });
      if (!current()) return;
      saved = true;
      setLoaded({ identity, value: updated }); setItems(null);
      setRecheckGoals({ identity, revision: updated.revision, goals, field });
      const next = await prepareCreationRequestWindow(requestId, { expected_revision: updated.revision, goals });
      if (!current()) return;
      prepared = true; setLoaded({ identity, value: next }); setRecheckGoals(null);
      const page = await getCreationRequestItems(requestId);
      if (current()) setItems(page);
    } catch (cause) {
      if (current()) {
        const label = profileLabels[field];
        const conflict = requestConflict(cause);
        setError(prepared ? "本组方案已核对，暂时看不到已创建的任务。请刷新当前状态。"
          : saved ? `${label}已保存，本组方案尚未重新核对。${conflict ? "请先刷新当前状态。" : "可以重新核对本组方案。"}`
            : conflict ? `制作要求与当前状态有冲突。请刷新当前状态后重新选择${label}。`
              : `暂时无法确认${label}是否保存。请先刷新当前状态。`);
      }
    } finally { if (current()) setPending(false); }
  }
  const remaining = value ? value.target_count - value.expanded_count : 0;
  const single = value?.target_count === 1 && value.output_relation === "single";
  const goals = single && value ? [value.goal] : goalsText.split("\n").map(line => line.trim()).filter(Boolean);
  const limit = Math.min(8, remaining);
  const validGoals = goals.length > 0 && goals.length <= limit && new Set(goals).size === goals.length;
  function prepareLanguageVersions(voices: { zh?: VoiceChoice; en?: VoiceChoice }) {
    if (!value) return;
    const commonName = Array.from(value.requirements.name || value.goal).slice(0, 100).join("");
    const versions: DeliveryGoal[] = [
      { goal: value.goal, name: commonName + " · 中文版", requirements: { language: "zh-CN", ...(voices.zh && { selected_voice: voices.zh }) } },
      { goal: value.goal, name: commonName + " · 英文版", requirements: { language: "en-US", ...(voices.en && { selected_voice: voices.en }) } },
    ];
    void mutate("prepare", () => prepareCreationRequestWindow(requestId, { expected_revision: value.revision, goals: versions }));
  }
  const tasks = items?.items.filter(item => item.task !== null) ?? [];

  return <section className={ui.panel} aria-label="创作目标">
    {!value ? <p role="status">{pending ? "正在读取创作目标…" : "尚未读取当前创作目标。"}</p> : <>
      <div className={ui.heading}><strong>{value.goal}</strong><p className={ui.summary}>目标 {value.target_count.toLocaleString()} 条视频 · 已建 {value.confirmed_count.toLocaleString()} 条任务</p><p className={ui.note}>{requestStates[value.status]}</p><p className={ui.note}>每条 {value.requirements.duration_target_seconds} 秒 · {value.requirements.aspect_ratio}</p>{value.confirmed_count > 0 ? <p className={ui.note}>{Object.entries(taskStates).filter(([status]) => value.task_status_counts[status] > 0).map(([status, label]) => `${label} ${value.task_status_counts[status]} 条`).join(" · ")}</p> : null}</div>
      {value.confirmed_count < value.target_count && <div className={ui.actions}><WorkMaterialImport /><WorkSourceImport key={identity} /></div>}
      {value.clarification_questions.length ? <section className={ui.section}><h3>需要补充</h3><ul className={ui.questions}>{value.clarification_questions.map((question, index) => <li key={index}>{question}</li>)}</ul>{value.material_scope.kind === "today_received" ? <><p className={ui.note}>来源范围需要核实；也可以明确选择当前素材库中的可用素材。</p><button className={ui.button} type="button" disabled={pending || value.output_relation === null} onClick={() => void mutate("update", () => updateCreationRequest(requestId, { expected_revision: value.revision, output_relation: value.output_relation, material_scope: "workspace_library" }))}>使用当前素材库</button></> : null}</section> : null}
      {value.target_count > 1 ? <section className={ui.section}><h3>这些视频的关系</h3>{value.confirmed_count > 0 ? <p>{relations.find(relation => relation.value === value.output_relation)?.label}</p> : <div className={ui.choices}>{relations.map(relation => <button className={ui.button} key={relation.value} type="button" aria-pressed={value.output_relation === relation.value} disabled={pending || value.output_relation === relation.value} onClick={() => void mutate("update", () => updateCreationRequest(requestId, { expected_revision: value.revision, output_relation: relation.value }))}>{relation.label}</button>)}</div>}</section> : null}
      {canChooseVoice ? <section className={ui.section} aria-label="本请求声音"><h3>本请求的声音</h3>
        <p className={ui.note}>选择已登记的可用声音版本，保存后重新核对本组方案。</p>
        <button className={ui.button} type="button" disabled={pending || voiceChoices?.loading} onClick={() => setVoiceRead(value => value + 1)}>重新读取声音</button>
        {voiceChoices?.loading ? <p role="status">正在读取可用声音…</p> : voiceChoices?.error ? <p role="alert">{voiceChoices.error}</p> : voiceChoices?.items.length ? <>
          <label><span>声音版本</span><AppSelect aria-label="声音版本" value={voiceSelection} disabled={pending} onValueChange={setVoiceSelection}>
            <AppSelectOption value="">选择可用声音</AppSelectOption>
            {voiceChoices.items.map(voice => <AppSelectOption key={profileKey(voice)} value={profileKey(voice)}>{voice.display_name || "已保存声音"} · {voice.version} · {voiceLanguages[voice.language]}</AppSelectOption>)}
          </AppSelect></label>
          <button className={ui.button} type="button" disabled={pending || !chosenVoice || voiceSelection === boundVoiceKey || window?.entries.some(entry => !entry.plan)} onClick={() => void saveProfileAndRecheck("selected_voice", chosenVoice)}>保存声音并重新核对</button>
        </> : <p>当前没有可用声音版本。<a href="/profiles">前往人物与声音</a></p>}
      </section> : null}
      {canChoosePerson ? <section className={ui.section} aria-label="本请求人物"><h3>本请求的人物</h3>
        <button className={ui.button} type="button" disabled={pending || personChoices?.loading} onClick={() => setPersonRead(value => value + 1)}>重新读取人物</button>
        {personChoices?.loading ? <p role="status">正在读取可用人物…</p> : personChoices?.error ? <p role="alert">{personChoices.error}</p> : personChoices?.items.length ? <>
          <label><span>人物版本</span><AppSelect aria-label="人物版本" value={personSelection} disabled={pending} onValueChange={setPersonSelection}>
            <AppSelectOption value="">选择可用人物</AppSelectOption>
            {personChoices.items.map(person => <AppSelectOption key={profileKey(person)} value={profileKey(person)}>{person.display_name} · {person.version}</AppSelectOption>)}
          </AppSelect></label>
          <button className={ui.button} type="button" disabled={pending || !chosenPerson || personSelection === boundPersonKey || window?.entries.some(entry => !entry.plan)} onClick={() => void saveProfileAndRecheck("selected_person", chosenPerson)}>保存人物并重新核对</button>
        </> : <p>当前没有可用人物版本。<a href="/profiles">前往人物与声音</a></p>}
      </section> : null}
      {retry ? <section className={ui.section}><p>{profileLabels[retry.field]}已保存，请重新核对本组方案后再确认任务。</p>
        <button className={ui.button} type="button" disabled={pending} onClick={() => void mutate("prepare", async () => {
          const next = await prepareCreationRequestWindow(requestId, { expected_revision: value.revision, goals: retry.goals });
          setRecheckGoals(previous => previous?.identity === identity ? null : previous); return next;
        })}>重新核对已保存{profileLabels[retry.field]}的方案</button></section> : null}
      {window?.status === "proposed" ? <section className={ui.section} aria-label="本组制作方案">
        <h3>本组 {window.entries.length} 条方案</h3>
        <DeviceProductionStatus />
        <div className={ui.entries}>{window.entries.map(entry => <article className={ui.entry} key={entry.ordinal}>
          <strong>第 {entry.ordinal} 条 · {entry.plan?.name}</strong>
          {entry.plan ? <>
            <p>{entry.plan.goal}</p>
            <p className={ui.note}>{entry.plan.aspect_ratio} · {entry.plan.duration_target_seconds} 秒 · {entry.plan.approved_clip_count} 个补充镜头</p>
            {entry.plan.blockers.map((blocker, index) => <p key={index}>{blocker.impact} {blocker.repair_action}</p>)}
            <details><summary>查看可用内容与制作依据</summary><PreflightFacts preview={entry.plan} /></details>
          </> : null}
        </article>)}</div>
        {needsMaterialRecheck ? <p role="status">片段用途已保存。请重新核对本组方案后再确认。</p> : null}
        <div className={ui.actions}>
          <WorkMaterialReview key={materialPlanKey} disabled={pending} matches={window.entries.flatMap(entry => entry.plan?.material_matches ?? [])}
            onSaved={() => {
              if (scopeCheck.current() && identity === currentIdentity.current) setChangedMaterialPlan(materialPlanKey);
            }} />
          <button className={ui.button} type="button" disabled={pending}
            onClick={() => void mutate("prepare", () => replanCreationRequestWindow(requestId, window.id, value.revision))}>重新核对本组方案</button>
          <button className={ui.primary} type="button" disabled={pending || needsMaterialRecheck || !window.entries.length || window.entries.some(entry => !entry.plan?.confirmable)}
            onClick={() => void mutate("confirm", () => confirmCreationRequestWindow(requestId, window.id, { expected_revision: value.revision, input_fingerprint: window.input_fingerprint }))}>确认创建本组任务</button>
        </div>
      </section> : remaining > 0 && value.status !== "awaiting_clarification" && value.output_relation !== null ? <section className={ui.section}><h3>{value.confirmed_count ? "准备下一组方案" : "准备方案"}</h3>
        {value.output_relation === "variants" && remaining >= 2 && !goalsText.trim() ?
          <BilingualDeliveryControls key={identity} pending={pending} requestVoice={value.requirements.selected_voice ?? undefined} onPrepare={prepareLanguageVersions} /> : null}
        {!single ? <><label htmlFor={`request-goals-${requestId}`}>每行写一条视频的具体目标</label><textarea className={ui.goals} id={`request-goals-${requestId}`} value={goalsText} onChange={event => changeGoals(event.target.value)} disabled={pending} /><p className={ui.note}>本次可准备 1–{limit} 条；分别写清主题、版本差异或分集内容。</p>{goals.length > limit ? <p role="alert">本次最多准备 {limit} 条，请减少本组目标。</p> : new Set(goals).size !== goals.length ? <p role="alert">请分别写出每条视频的具体目标。</p> : null}</> : null}<button className={ui.primary} type="button" disabled={pending || !validGoals} onClick={() => void mutate("prepare", () => prepareCreationRequestWindow(requestId, { expected_revision: value.revision, goals: goals.map(goal => ({ goal })) }), true)}>准备本组方案</button></section> : null}
      {tasks.length || items?.has_more ? <section className={ui.section} aria-label="已创建的任务"><h3>已创建的任务</h3><div className={ui.entries}>{tasks.map(entry => <article className={ui.entry} key={entry.ordinal}><a href={`/tasks/${encodeURIComponent(entry.task!.id)}`}>第 {entry.ordinal} 条 · {entry.task!.name}</a><p className={ui.note}>{creationTaskShortStatus(entry.task!.stage_status, entry.task!.stage)}</p></article>)}</div><div className={ui.actions}><button className={ui.button} disabled={pending} type="button" onClick={() => void readPage(0)}>返回首组任务</button>{items?.has_more && items.next_after_ordinal !== null ? <button className={ui.button} disabled={pending} type="button" onClick={() => void readPage(items.next_after_ordinal!)}>查看下一组任务</button> : null}</div></section> : null}
    </>}
    {error ? <div className={ui.error} role="alert"><AssistantFailureMessage summary={error} /></div> : null}
    <div className={ui.actions}><button className={ui.button} disabled={pending} type="button" onClick={() => void load()}>{pending ? "读取中…" : "刷新当前状态"}</button></div>
  </section>;
}
