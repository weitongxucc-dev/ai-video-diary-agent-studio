"use client";

import { useLayoutEffect, useRef, useState } from "react";
import type { TaskLlmThinkingLevel } from "./types/assistant";

export const thinkingLevels: readonly TaskLlmThinkingLevel[] = ["off", "minimal", "low", "medium", "high", "xhigh", "max"];

export type DialogPreferences = {
  defaultModel: string | null;
  pinnedModels: string[];
  modelEffort: Record<string, TaskLlmThinkingLevel>;
  showModel: boolean;
  showThinking: boolean;
  capacityStyle: "ring" | "ring-number";
  lowCapacityReminder: boolean;
  sendKey: "enter" | "mod-enter";
};

export const defaultDialogPreferences: DialogPreferences = {
  defaultModel: null,
  pinnedModels: [],
  modelEffort: {},
  showModel: true,
  showThinking: true,
  capacityStyle: "ring-number",
  lowCapacityReminder: true,
  sendKey: "enter",
};

function isThinkingLevel(value: unknown): value is TaskLlmThinkingLevel {
  return typeof value === "string" && thinkingLevels.some(level => level === value);
}

function parsePreferences(value: string | null): DialogPreferences {
  if (value === null) return defaultDialogPreferences;
  const data: unknown = JSON.parse(value);
  if (!data || typeof data !== "object" || Array.isArray(data)) throw new Error("无法读取对话偏好。");
  const saved = data as Partial<DialogPreferences>;
  const defaultModel = saved.defaultModel;
  if (defaultModel !== null && (typeof defaultModel !== "string" || !defaultModel.trim())) {
    throw new Error("无法读取已选的默认模型。");
  }
  return {
    defaultModel,
    pinnedModels: Array.isArray(saved.pinnedModels) ? [...new Set(saved.pinnedModels.filter(key => typeof key === "string"))] : [],
    modelEffort: saved.modelEffort && typeof saved.modelEffort === "object" && !Array.isArray(saved.modelEffort)
      ? Object.fromEntries(Object.entries(saved.modelEffort).filter((entry): entry is [string, TaskLlmThinkingLevel] => isThinkingLevel(entry[1]))) : {},
    showModel: saved.showModel !== false,
    showThinking: saved.showThinking !== false,
    capacityStyle: saved.capacityStyle === "ring" ? "ring" : "ring-number",
    lowCapacityReminder: saved.lowCapacityReminder !== false,
    sendKey: saved.sendKey === "mod-enter" ? "mod-enter" : "enter",
  };
}

type SavedPreferences = { key: string; value: DialogPreferences; readFailed: boolean; writeFailed: boolean };
const preferencesChanged = "dialog-preferences-changed";

export function useDialogPreferences(workspaceId: string | null | undefined, memberId: string | null, ownsMember: (member: string) => boolean) {
  const key = workspaceId && memberId ? `ai-video-diary.dialog-preferences.v1:${JSON.stringify([workspaceId, memberId])}` : null;
  const activeKey = useRef(key);
  activeKey.current = key;
  const [saved, setSaved] = useState<SavedPreferences | null>(null);
  const current = saved?.key === key ? saved : null;

  useLayoutEffect(() => {
    activeKey.current = key;
    if (!key) return;
    function read() {
      if (!key || !memberId || !ownsMember(memberId) || activeKey.current !== key) return;
      try {
        setSaved({ key, value: parsePreferences(localStorage.getItem(key)), readFailed: false, writeFailed: false });
      } catch {
        setSaved(previous => ({ key, value: previous?.key === key ? previous.value : defaultDialogPreferences,
          readFailed: true, writeFailed: previous?.key === key && previous.writeFailed }));
      }
    }
    function onStorage(event: StorageEvent) {
      if (event.key === key || event.key === null) read();
    }
    function onSave(event: Event) {
      if ((event as CustomEvent<string>).detail === key) read();
    }
    read();
    window.addEventListener("storage", onStorage);
    window.addEventListener(preferencesChanged, onSave);
    return () => {
      window.removeEventListener("storage", onStorage);
      window.removeEventListener(preferencesChanged, onSave);
      activeKey.current = null;
    };
  }, [key, memberId, ownsMember]);

  function savePreferences(value: DialogPreferences) {
    if (!key || !memberId || !ownsMember(memberId) || activeKey.current !== key) return false;
    try {
      localStorage.setItem(key, JSON.stringify(value));
    } catch {
      setSaved(previous => ({ key, value: previous?.key === key ? previous.value : defaultDialogPreferences,
        readFailed: previous?.key === key && previous.readFailed, writeFailed: true }));
      return false;
    }
    setSaved({ key, value, readFailed: false, writeFailed: false });
    window.dispatchEvent(new CustomEvent(preferencesChanged, { detail: key }));
    return true;
  }

  const preferenceReadFailed = current?.readFailed === true;
  const preferenceError = current?.writeFailed ? "write" : preferenceReadFailed ? "read" : null;
  return { preferenceScope: key, preferences: current?.value ?? defaultDialogPreferences,
    preferenceReadFailed, preferenceError, savePreferences };
}
