"use client";

import { AppSelect, AppSelectOption } from "@/components/AppSelect";
import Link from "next/link";
import { useId, useState, type FormEvent } from "react";
import { listVideoTemplates, saveVideoTemplate } from "@/lib/api";
import type { VideoTemplate } from "@/lib/types";
import styles from "./CreationTaskWorkspace.module.css";
import own from "./TemplateLibraryWorkspace.module.css";
import { HomeCardDialog } from "./HomeCardDialog";

export function SaveVideoTemplateForm({ taskId, onEditingChange }: { taskId: string; onEditingChange: (editing: boolean) => void }) {
  const [opened, setOpened] = useState(false);
  const [templates, setTemplates] = useState<VideoTemplate[]>([]);
  const [target, setTarget] = useState("");
  const [name, setName] = useState("");
  const [style, setStyle] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState<VideoTemplate | null>(null);
  const formId = useId();
  const close = () => { setOpened(false); onEditingChange(false); };
  async function readTemplates() {
    setPending(true); setError("");
    try { setTemplates((await listVideoTemplates()).items.filter((item) => item.origin === "user" && item.can_edit === true)); }
    catch { setError("暂时无法读取已有模板。"); }
    finally { setPending(false); }
  }
  function open() {
    setOpened(true); onEditingChange(true); void readTemplates();
  }
  async function save(event: FormEvent) {
    event.preventDefault(); if (pending) return;
    setPending(true); setError("");
    const previous = latest.find((item) => item.id === target);
    if (target && !previous) {
      setError("所选模板已不可用。请重新读取并选择，当前输入仍在。");
      setPending(false);
      return;
    }
    try { setSaved(await saveVideoTemplate(taskId, { name: name.trim(), style_instruction: style.trim(), ...(previous ? { template_id: previous.id, expected_version: previous.version } : {}) })); onEditingChange(false); }
    catch { setError("暂时无法确认模板是否已保存。本次输入仍在，请核对我的模板后再保存。"); }
    finally { setPending(false); }
  }
  if (!opened) return <button className={styles.secondaryButton} type="button" onClick={() => void open()}>保存为视频模板</button>;
  if (saved) return <p role="status">已保存“{saved.name}”v{saved.version}。<Link href="/templates">前往我的模板</Link></p>;
  const latest = templates.filter((item) => !templates.some((other) => other.id === item.id && other.version > item.version));
  return <HomeCardDialog kind="config" title="保存视频模板" onClose={close} footer={<><button className={styles.secondaryButton} type="button" onClick={close}>取消</button><button className="modern-primary-button" form={formId} disabled={pending || !name.trim()} type="submit">{pending ? "正在处理…" : "保存模板设置"}</button></>}>
  <form id={formId} onSubmit={save} className={own.editForm} aria-label="保存视频模板">
    <label><span>保存方式</span><AppSelect disabled={pending} value={target} onValueChange={newValue => { const value = newValue; setTarget(value); const item = latest.find((item) => item.id === value); if (item) { setName(item.name); setStyle(item.settings.style_instruction); } }}><AppSelectOption value="">新建我的模板</AppSelectOption>{latest.map((item) => <AppSelectOption key={item.id} value={item.id}>{item.name} · 保存为 v{item.version + 1}</AppSelectOption>)}</AppSelect></label>
    <label><span>模板名称</span><input required maxLength={120} value={name} disabled={pending} onChange={(event) => setName(event.target.value)} /></label>
    <label><span>新文案的风格要求（可选）</span><textarea maxLength={500} value={style} disabled={pending} onChange={(event) => setStyle(event.target.value)} placeholder="例如：短句，先讲结论，再给操作步骤" /></label>
    <p>保留画幅、节奏、字幕样式与图文组件；新作品中重新选择素材与声音。</p>
    {error ? <div role="alert"><p>{error}</p><button type="button" disabled={pending} onClick={() => void readTemplates()}>重新读取已有模板</button></div> : null}
  </form></HomeCardDialog>;
}
