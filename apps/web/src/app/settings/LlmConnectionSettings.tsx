"use client";

import { Cloud } from "lucide-react";
import { useCallback, useEffect, useId, useRef, useState, type FormEvent } from "react";
import { AppSelect, AppSelectOption } from "@/components/AppSelect";
import { HomeCardDialog } from "@/components/HomeCardDialog";
import { Button } from "@/components/ui/button";
import { useWorkspaceBoot } from "@/components/WorkspaceBootContext";
import {
  LlmRecoveryRequired, listLlmConnections,
  updateLlmConnection,
  type LlmConnection,
  type LlmConnectionProvider,
} from "@/lib/api/llm-connections";
import { ApiRequestError } from "@/lib/api/transport";
import { isLocalAuthMode } from "@/lib/auth/routing";
import { llmProviderPreset } from "@/lib/llm-providers";
import {
  ensureLocalMemberIdentity,
  readLocalMemberToken,
  subscribeLocalMemberTokenChanges,
} from "@/lib/local-member-auth";
import styles from "./SettingsWorkspace.module.css";

const providers = ["deepseek", "minimax"] as const;
const noAccess = "当前成员没有管理额外连接的权限。";
const readError = "暂时无法读取额外连接。请重新读取后再修改。";

type Editor = {
  provider: LlmConnectionProvider;
  connection: LlmConnection | null;
  action: "save" | "delete";
  model: string;
};
type ListState = { items: LlmConnection[] | null; fresh: boolean; issue: string | null };
const initialList: ListState = { items: null, fresh: false, issue: null };

function connectionFor(items: LlmConnection[] | null, provider: LlmConnectionProvider) {
  return items?.find(item => item.provider === provider && item.connection_id === provider) ?? null;
}

function connectionStatus(connection: LlmConnection | null) {
  if (!connection) return "尚未添加";
  if (connection.configured === null) return "配置状态待确认";
  return connection.configured ? "已配置" : "配置待补充";
}

export function LlmConnectionSettings() {
  const { blocked } = useWorkspaceBoot();
  const local = isLocalAuthMode();
  const [list, setList] = useState(initialList);
  const [editor, setEditor] = useState<Editor | null>(null);
  const [busy, setBusy] = useState<"read" | "write" | null>(null);
  const [notice, setNotice] = useState("");
  const [denied, setDenied] = useState(false);
  const [epoch, setEpoch] = useState(0);
  const formId = useId();
  const active = useRef<AbortController | null>(null);
  const scopeToken = useRef<string | null>(null);
  const anchor = useRef<HTMLButtonElement | null>(null);

  const reload = useCallback(async () => {
    if (active.current) return;
    const controller = new AbortController();
    active.current = controller;
    setBusy("read");
    setList(previous => ({ ...previous, fresh: false, issue: null }));
    let token: string | null = null;
    try {
      if (local && !readLocalMemberToken()) await ensureLocalMemberIdentity();
      if (controller.signal.aborted) return;
      token = readLocalMemberToken();
      if (local && !token) throw new Error(readError);
      const result = await listLlmConnections(controller.signal);
      if (!controller.signal.aborted && (!local || readLocalMemberToken() === token)) {
        scopeToken.current = token;
        setList({ items: result.items, fresh: true, issue: null });
      }
    } catch (error) {
      if (controller.signal.aborted || (token && local && readLocalMemberToken() !== token)) return;
      const forbidden = error instanceof ApiRequestError && [401, 403].includes(error.status);
      setDenied(previous => previous || forbidden);
      setList(previous => ({
        items: forbidden ? null : previous.items,
        fresh: false,
        issue: forbidden ? noAccess : readError,
      }));
    } finally {
      if (active.current === controller) {
        active.current = null;
        setBusy(null);
      }
    }
  }, [local]);

  useEffect(() => {
    if (!local) return;
    return subscribeLocalMemberTokenChanges(() => {
      active.current?.abort();
      active.current = null;
      scopeToken.current = null;
      setBusy(null);
      setDenied(false);
      setEditor(null);
      setNotice("");
      setList(initialList);
      setEpoch(value => value + 1);
    });
  }, [local]);

  useEffect(() => {
    if (!blocked) void reload();
    return () => {
      active.current?.abort();
      active.current = null;
    };
  }, [blocked, epoch, reload]);

  const revision = editor?.connection?.revision ?? null;
  const editorIsCurrent = editor && (connectionFor(list.items, editor.provider)?.revision ?? null) === revision;

  function edit(provider: LlmConnectionProvider, action: Editor["action"], trigger: HTMLButtonElement) {
    const connection = connectionFor(list.items, provider);
    if (!list.fresh || busy || denied || (action === "delete" && !connection)) return;
    anchor.current = trigger;
    setEditor({ provider, connection, action, model: connection?.model ?? "" });
    setNotice("");
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!editor || !editorIsCurrent || !list.fresh || denied || active.current) return;
    const token = readLocalMemberToken();
    if (local && (!token || scopeToken.current !== token)) return;
    const { provider, action, connection, model } = editor;
    const key = String(new FormData(event.currentTarget).get("api_key") ?? "").trim();
    if ((action === "delete" && !connection) || (action === "save" && (!model || (!connection && !key)))) return;

    const controller = new AbortController();
    active.current = controller;
    setBusy("write");
    try {
      const result = await updateLlmConnection(action === "delete" && connection
        ? { action, provider, expected_revision: connection.revision }
        : {
          action: "save", provider, expected_revision: revision, model,
          ...(!connection ? { base_url: llmProviderPreset(provider).baseUrl } : {}),
          ...(key ? { api_key: key } : {}),
        }, controller.signal);
      if (controller.signal.aborted || (local && readLocalMemberToken() !== token)) return;
      setList({ items: result.items, fresh: true, issue: null });
      setEditor(null);
      setNotice(action === "delete" ? "额外连接已移除。" : "额外连接已保存。");
    } catch (error) {
      if (controller.signal.aborted || (local && readLocalMemberToken() !== token)) return;
      const status = error instanceof ApiRequestError ? error.status : 0;
      if (error instanceof LlmRecoveryRequired) {
        setList(previous => ({ ...previous, issue: error.message }));
        return;
      }
      const forbidden = [401, 403].includes(status);
      if (forbidden) setDenied(true);
      setList(previous => ({
        items: status === 401 ? null : previous.items,
        fresh: false,
        issue: forbidden ? noAccess : status === 409
          ? "连接设置已变化。请重新读取，核对当前设置后再修改。"
          : status === 400 || status === 422
            ? "这次更改未保存。请重新读取，并核对模型和密钥后再修改。"
            : "暂时无法确认这次更改是否已保存。请先重新读取，再决定是否修改。",
      }));
    } finally {
      if (active.current === controller) {
        active.current = null;
        setBusy(null);
      }
    }
  }

  if (blocked) return null;

  const preset = editor ? llmProviderPreset(editor.provider) : null;
  const models = preset && editor
    ? Array.from(new Set(editor.connection ? [...preset.models, editor.connection.model] : preset.models))
    : [];
  const retryButton = <Button variant="outline" disabled={busy !== null || denied} onClick={() => void reload()} type="button">
    {busy === "read" ? "正在读取额外连接…" : "重新读取额外连接"}
  </Button>;
  return <section className={`${styles.auxiliary} ${styles.extraConnections}`} aria-label="额外对话连接">
    <h2>额外对话连接</h2>
    <p>保存后可在作品中选择。使用时可能产生费用。</p>
    {notice ? <p role="status">{notice}</p> : null}
    {!editor && list.issue ? <p role="alert">{list.issue}</p> : null}
    {!editor && list.issue && !denied ? retryButton : null}
    {!list.items && !list.issue ? <p role="status">正在读取额外连接…</p> : null}
    {list.items ? <ul className={styles.connectionList}>
      {providers.map(provider => {
        const option = llmProviderPreset(provider);
        const connection = connectionFor(list.items, provider);
        return <li key={provider}>
          <div>
            <strong><Cloud aria-hidden="true" size={16} />{option.label}</strong>
            <span>{connection?.model ? `${connection.model} · ` : ""}{connectionStatus(connection)}</span>
          </div>
          <div className="settings-actions">
            <Button type="button" variant="outline" disabled={!list.fresh || busy !== null || denied}
              aria-label={`${connection ? "编辑连接" : "添加连接"} ${option.label}`}
              onClick={event => edit(provider, "save", event.currentTarget)}>
              {connection ? "编辑连接" : "添加连接"}
            </Button>
            {connection ? <Button type="button" variant="ghost" disabled={!list.fresh || busy !== null || denied}
              aria-label={`移除连接 ${option.label}`}
              onClick={event => edit(provider, "delete", event.currentTarget)}>移除连接</Button> : null}
          </div>
        </li>;
      })}
    </ul> : null}
    {editor && preset ? <HomeCardDialog
      anchor={anchor}
      kind={editor.action === "delete" ? "confirmation" : "config"}
      title={`${editor.action === "delete" ? "移除" : editor.connection ? "编辑" : "添加"} ${preset.label} 连接`}
      onClose={() => { if (busy !== "write") setEditor(null); }}
      footer={<>
        <Button type="button" variant="outline" disabled={busy === "write"} onClick={() => setEditor(null)}>关闭</Button>
        <Button form={formId} type="submit" disabled={busy !== null || denied || !list.fresh || !editorIsCurrent || (editor.action === "save" && !editor.model)}>
          {editor.action === "delete" ? "确认移除" : "保存额外连接"}
        </Button>
      </>}>
      <form id={formId} className="settings-form" onSubmit={submit}>
        {editor.action === "delete"
          ? <p>移除后，作品将无法再选择此连接。默认连接继续使用。</p>
          : <>
            <label className="settings-field">
              <span>模型</span>
              <AppSelect aria-label="额外连接模型" value={editor.model} disabled={busy !== null || denied || !editorIsCurrent}
                onValueChange={model => setEditor({ ...editor, model })}>
                <AppSelectOption value="" disabled>选择模型</AppSelectOption>
                {models.map(model => <AppSelectOption key={model} value={model}>{model}</AppSelectOption>)}
              </AppSelect>
            </label>
            <label className="settings-field">
              <span>连接密钥</span>
              <input type="password" name="api_key" autoComplete="off" required={!editor.connection}
                disabled={busy !== null || denied || !editorIsCurrent}
                placeholder={editor.connection ? "留空保留当前密钥" : "填写服务商提供的密钥"} />
            </label>
          </>}
        {list.issue ? <p role="alert">{list.issue}</p> : null}
        {list.issue && !list.fresh && !denied ? retryButton : null}
        {!list.issue && !editorIsCurrent ? <p role="status">连接设置已变化。请关闭此窗口，查看最新设置。</p> : null}
      </form>
    </HomeCardDialog> : null}
  </section>;
}
