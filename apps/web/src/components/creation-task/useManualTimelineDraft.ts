"use client";

import { useState } from "react";
import type { InsertDraft } from "../VideoEditor";

type TimelineDraft = { clipId: string; versionId: string | null; held: boolean };

type SourceRangeDraft = TimelineDraft & {
  versionId: string;
  candidateName: string;
  input: InsertDraft & { target: NonNullable<InsertDraft["target"]>; range: NonNullable<InsertDraft["range"]> };
};

type ClipSplitDraft = TimelineDraft & { seconds: string };

const sourceKey = "source-range-draft:";
const splitKey = "clip-split-draft:";
// Failed writes still have unsaved input in memory, until explicitly resolved.
const unsaved = new Set<string>();

export function publishPendingTimelineDrafts(event?: StorageEvent) {
  const report = window.electronAPI?.setPendingTimelineDrafts;
  if (!report) return;
  const prefixFor = (key: string) => [sourceKey, splitKey].find(prefix => key.startsWith(prefix));
  if (event?.key && !prefixFor(event.key)) return;
  const pending = new Set<string>();
  try {
    const keys = new Set(unsaved);
    for (let i = 0; i < localStorage.length; i++) {
      const key = localStorage.key(i);
      if (key && prefixFor(key)) keys.add(key);
    }
    for (const key of keys) {
      const prefix = prefixFor(key)!;
      const raw = localStorage.getItem(key);
      if (!unsaved.has(key) && raw) {
        try {
          if (JSON.parse(raw)?.held === true) continue;
        } catch {
          // A corrupt entry can block its own editor only.
        }
      }
      pending.add(key.slice(prefix.length));
    }
  } catch {
    report(null);
    return;
  }
  report([...pending]);
}

function isTimelineDraft(value: TimelineDraft): boolean {
  return typeof value.clipId === "string" && (typeof value.versionId === "string" || value.versionId === null)
    && typeof value.held === "boolean";
}

function readDraft<T extends TimelineDraft>(key: string | null, valid: (value: T) => boolean): T | null {
  if (!key || typeof window === "undefined") return null;
  try {
    const raw = localStorage.getItem(key);
    if (!raw) return null;
    const value = JSON.parse(raw) as T;
    return isTimelineDraft(value) && valid(value) ? value : null;
  } catch {
    return null;
  }
}

function useManualTimelineDraft<T extends TimelineDraft>(key: string | null, valid: (value: T) => boolean) {
  const [entry, setEntry] = useState(() => ({ key, value: readDraft(key, valid), storageError: false }));
  const current = entry.key === key ? entry : { key, value: readDraft(key, valid), storageError: false };
  if (entry.key !== key) setEntry(current);
  function save(value: T | null) {
    try {
      if (key && value) localStorage.setItem(key, JSON.stringify(value));
      else if (key) localStorage.removeItem(key);
      if (key) unsaved.delete(key);
      setEntry({ key, value, storageError: !key && Boolean(value) });
    } catch {
      if (key) unsaved.add(key);
      setEntry({ key, value: value ? { ...value, held: false } : null, storageError: true });
    }
    // Typing more digits in an already protected draft doesn't change admission.
    if (key && (unsaved.has(key) || current.storageError || !value || !current.value
      || current.value.held !== value.held)) publishPendingTimelineDrafts();
  }

  return [current.value, save, current.storageError] as const;
}

export function useSourceRangeDraft(memberTaskScope: string | null) {
  return useManualTimelineDraft<SourceRangeDraft>(memberTaskScope && sourceKey + memberTaskScope, value => {
    const { range, target } = value.input;
    return typeof value.versionId === "string" && typeof value.candidateName === "string"
      && ["insert", "overwrite"].includes(target.operation) && Number.isFinite(target.seconds)
      && typeof range.candidateKey === "string" && typeof range.start === "string" && typeof range.end === "string"
      && typeof value.input.overwriteEnd === "string";
  });
}

export function useClipSplitDraft(memberTaskScope: string | null) {
  return useManualTimelineDraft<ClipSplitDraft>(memberTaskScope && splitKey + memberTaskScope,
    value => typeof value.seconds === "string");
}
