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
      setEntry({ key, value, storageError: !key && Boolean(value) });
    } catch {
      setEntry({ key, value: value ? { ...value, held: false } : null, storageError: true });
    }
  }

  return [current.value, save, current.storageError] as const;
}

export function useSourceRangeDraft(memberTaskScope: string | null) {
  return useManualTimelineDraft<SourceRangeDraft>(memberTaskScope && `source-range-draft:${memberTaskScope}`, value => {
    const { range, target } = value.input;
    return typeof value.versionId === "string" && typeof value.candidateName === "string"
      && ["insert", "overwrite"].includes(target.operation) && Number.isFinite(target.seconds)
      && typeof range.candidateKey === "string" && typeof range.start === "string" && typeof range.end === "string"
      && typeof value.input.overwriteEnd === "string";
  });
}

export function useClipSplitDraft(memberTaskScope: string | null) {
  return useManualTimelineDraft<ClipSplitDraft>(memberTaskScope && `clip-split-draft:${memberTaskScope}`,
    value => typeof value.seconds === "string");
}
