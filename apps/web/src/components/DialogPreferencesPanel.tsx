"use client";

import { useEffect, useId, useState } from "react";
import { getAssistantCapabilities } from "@/lib/api/assistant";
import { listLlmConnections } from "@/lib/api/llm-connections";
import { getProductionFoundation } from "@/lib/api/production";
import { defaultDialogPreferences, useDialogPreferences } from "@/lib/dialog-preferences";
import { Button } from "./ui/button";
import { connectionModelOptions, providerLabel, thinkingLevelLabel, workspaceModelOption, type DialogModelOption } from "./dialog-model-options";
import { useDialogMember } from "./useDialogMember";
import type { useTaskLlmConnection } from "./useTaskLlmConnection";
import "./DialogPreferencesPanel.css";

type FormProps = ReturnType<typeof useDialogPreferences> & {
  options: DialogModelOption[];
  workspaceModel: DialogModelOption | null;
  loading: boolean;
  canChooseModels: boolean;
  modelsUnavailable: boolean;
  reload: () => void;
  onClose?: () => void;
};

function PreferencesForm({ preferenceScope, preferences, preferenceError, savePreferences, options,
  workspaceModel, loading, canChooseModels, modelsUnavailable, reload, onClose }: FormProps) {
  const title = useId();
  const [draft, setDraft] = useState(preferences);
  const [saved, setSaved] = useState(false);
  const [edited, setEdited] = useState(false);
  const [settingsModel, setSettingsModel] = useState<string>();
  // The first browser read can arrive after mount. Keep edits local until saved.
  const values = edited ? draft : preferences;
  const edit = <K extends keyof typeof draft>(key: K, value: (typeof draft)[K]) => {
    setEdited(true);
    setSaved(false);
    setDraft(previous => ({ ...(edited ? previous : preferences), [key]: value }));
  };
  const models = workspaceModel ? [workspaceModel, ...options] : options;
  const defaultMissing = Boolean(values.defaultModel && !options.some(model => model.key === values.defaultModel));
  const effortModel = models.find(model => model.key === (settingsModel ?? values.defaultModel ?? workspaceModel?.key));
  const effort = effortModel && values.modelEffort[effortModel.key];
  const availableEfforts = effortModel?.thinkingLevels ?? [];
  function modelLabel(model: DialogModelOption) {
    const duplicate = models.some(other => other.key !== model.key && other.name === model.name && other.provider === model.provider);
    const name = duplicate && model.name !== model.model ? `${model.name} · ${model.model}` : model.name;
    return `${name} · ${model.connection_id === "default" ? "工作区默认" : providerLabel(model.provider)}`;
  }

  return <section className="dialog-preferences-panel" aria-label={onClose ? "对话偏好" : undefined}
    aria-labelledby={onClose ? undefined : title}>
    {!onClose && <h2 id={title}>对话偏好</h2>}
    {!preferenceScope ? <p role="status">确认当前工作区和身份后，可以修改对话偏好。</p> : null}
    {preferenceError ? <p role="alert">{preferenceError === "write"
      ? "偏好未能保存，改动仍在。请重试。" : "暂时无法读取已保存的偏好。可重新设置后保存。"}</p> : null}
    <form onSubmit={event => {
      event.preventDefault();
      if (savePreferences(values)) {
        setSaved(true);
        setEdited(false);
        onClose?.();
      }
    }}>
      {canChooseModels ? <fieldset disabled={!preferenceScope}>
        <legend>模型与思考</legend>
        {loading ? <p role="status">正在核对已保存的模型…</p> : null}
        {modelsUnavailable ? <p role="status">暂时无法核对已保存的模型。 <Button type="button" variant="ghost" onClick={reload}>重新读取</Button></p> : null}
        <label className="dialog-preferences-row">默认模型
          <select value={values.defaultModel ?? ""} onChange={event => {
            edit("defaultModel", event.target.value || null);
            setSettingsModel(undefined);
          }}>
            <option value="">{workspaceModel ? `工作区默认 · ${workspaceModel.name}` : "跟随工作区"}</option>
            {defaultMissing ? <option value={values.defaultModel ?? ""} disabled>已选模型待核对</option> : null}
            {options.map(model => <option key={model.key} value={model.key}
              disabled={model.configured !== true || loading || modelsUnavailable}>
              {modelLabel(model)}{model.configured !== true ? " · 待确认" : ""}
            </option>)}
          </select>
        </label>
        {models.length ? <>
          <label className="dialog-preferences-row">调整哪个型号
            <select value={effortModel?.key ?? ""} onChange={event => setSettingsModel(event.target.value)}>
              {!effortModel ? <option value="" disabled>选择一个型号</option> : null}
              {models.map(model => <option key={model.key} value={model.key}>{modelLabel(model)}</option>)}
            </select>
          </label>
          {effortModel && (availableEfforts.length || effort) ? <label className="dialog-preferences-row">默认思考强度
            <select value={effort ?? ""} disabled={effortModel.connection_id !== "default" && (loading || modelsUnavailable)}
              onChange={event => {
                const updated = { ...values.modelEffort };
                const level = availableEfforts.find(value => value === event.target.value);
                if (level) updated[effortModel.key] = level;
                else delete updated[effortModel.key];
                edit("modelEffort", updated);
              }}>
              <option value="">跟随模型</option>
              {effort && !availableEfforts.includes(effort) ? <option value={effort} disabled>已选档位需重选</option> : null}
              {availableEfforts.map(level => <option key={level} value={level}>{thinkingLevelLabel[level]}</option>)}
            </select>
          </label> : null}
        </> : null}
      </fieldset> : null}
      {canChooseModels && models.length ? <fieldset disabled={!preferenceScope}>
        <legend>常用模型</legend>
        {models.map(model => <label key={model.key} className="dialog-preferences-check">
          <input type="checkbox" checked={values.pinnedModels.includes(model.key)} onChange={event => edit("pinnedModels",
            event.target.checked ? [...values.pinnedModels, model.key] : values.pinnedModels.filter(key => key !== model.key))}/>
          <span>{modelLabel(model)}</span>
        </label>)}
      </fieldset> : null}
      <fieldset disabled={!preferenceScope}>
        <legend>输入框</legend>
        <label className="dialog-preferences-check"><input type="checkbox" checked={values.showModel}
          onChange={event => edit("showModel", event.target.checked)}/>显示模型名称</label>
        <label className="dialog-preferences-check"><input type="checkbox" checked={values.showThinking}
          onChange={event => edit("showThinking", event.target.checked)}/>显示思考强度</label>
        <label className="dialog-preferences-row">剩余容量
          <select value={values.capacityStyle} onChange={event => edit("capacityStyle", event.target.value === "ring" ? "ring" : "ring-number")}>
            <option value="ring">圆环</option><option value="ring-number">圆环与数字</option>
          </select>
        </label>
        <label className="dialog-preferences-check"><input type="checkbox" checked={values.lowCapacityReminder}
          onChange={event => edit("lowCapacityReminder", event.target.checked)}/>余量较少时显示数字</label>
        <label className="dialog-preferences-row">发送快捷键
          <select value={values.sendKey} onChange={event => edit("sendKey", event.target.value === "mod-enter" ? "mod-enter" : "enter")}>
            <option value="enter">Enter</option><option value="mod-enter">⌘ / Ctrl + Enter</option>
          </select>
        </label>
        <p>Shift + Enter 换行</p>
      </fieldset>
      <div className="dialog-preferences-actions">
        <Button type="button" variant="ghost" disabled={!preferenceScope} onClick={() => {
          setDraft(defaultDialogPreferences);
          setSettingsModel(undefined);
          setEdited(true);
          setSaved(false);
        }}>恢复默认</Button>
        <Button type="button" variant="outline" onClick={() => {
          setEdited(false);
          setSettingsModel(undefined);
          setSaved(false);
          onClose?.();
        }}>取消</Button>
        <Button type="submit" disabled={!preferenceScope}>保存</Button>
      </div>
      {saved ? <p role="status">对话偏好已保存。</p> : null}
    </form>
  </section>;
}

export function DialogPreferencesPanel({ model, onClose }: {
  model: ReturnType<typeof useTaskLlmConnection>;
  onClose: () => void;
}) {
  const { load, canChooseModels } = model;
  useEffect(() => { if (canChooseModels) load(); }, [canChooseModels, load]);
  return <PreferencesForm key={model.preferenceScope} {...model} loading={model.catalog?.status === "loading"}
    modelsUnavailable={model.catalog?.status === "unavailable"} reload={load} onClose={onClose}/>;
}

type SettingsModels = {
  member: string;
  memberVersion: number;
  workspaceId: string | null;
  workspaceModel: DialogModelOption | null;
  options: DialogModelOption[];
  unavailable: boolean;
};

export function DialogPreferencesSettings() {
  const { member, memberVersion, ownsMember } = useDialogMember(true);
  const [result, setResult] = useState<SettingsModels | null>(null);
  const [reloadCount, setReloadCount] = useState(0);
  const verified = result?.member === member && result.memberVersion === memberVersion ? result : null;
  const personal = useDialogPreferences(verified?.workspaceId, member, ownsMember);
  useEffect(() => {
    if (!member) return;
    const controller = new AbortController();
    const ownsRead = () => !controller.signal.aborted && ownsMember(member, memberVersion);
    void getProductionFoundation().then(async foundation => {
      if (!ownsRead()) return;
      const workspaceId = foundation.profile.workspace_id;
      const [catalog, capability] = await Promise.allSettled([
        listLlmConnections(controller.signal), getAssistantCapabilities(controller.signal),
      ]);
      if (ownsRead()) setResult({ member, memberVersion, workspaceId,
        options: catalog.status === "fulfilled" ? connectionModelOptions(catalog.value.items) : [],
        workspaceModel: capability.status === "fulfilled" ? workspaceModelOption(capability.value.default_llm) : null,
        unavailable: catalog.status === "rejected" || capability.status === "rejected" });
    }).catch(() => {
      if (ownsRead()) setResult({ member, memberVersion, workspaceId: null, workspaceModel: null, options: [], unavailable: true });
    });
    return () => controller.abort();
  }, [member, memberVersion, ownsMember, reloadCount]);

  return <PreferencesForm key={personal.preferenceScope} {...personal} options={verified?.options ?? []}
    workspaceModel={verified?.workspaceModel ?? null} loading={Boolean(member && !verified)}
    canChooseModels modelsUnavailable={verified?.unavailable ?? false} reload={() => setReloadCount(count => count + 1)}/>;
}
