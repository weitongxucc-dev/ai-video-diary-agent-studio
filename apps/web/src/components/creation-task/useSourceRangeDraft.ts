"use client";

import { useState } from "react";
import type { InsertDraft } from "../VideoEditor";

export type SourceRangeDraft = {
  clipId: string; versionId: string; candidateName: string; held: boolean;
  input: InsertDraft & { target: NonNullable<InsertDraft["target"]>; range: NonNullable<InsertDraft["range"]> };
};

function readDraft(key: string | null): SourceRangeDraft | null {
  if (!key || typeof window === "undefined") return null;
  try {
    const raw = localStorage.getItem(key);
    if (!raw) return null;
    const value = JSON.parse(raw) as SourceRangeDraft;
    const { range, target } = value.input;
    if (typeof value.clipId !== "string" || typeof value.versionId !== "string"
        || typeof value.candidateName !== "string" || typeof value.held !== "boolean"
        || !["insert", "overwrite"].includes(target.operation) || !Number.isFinite(target.seconds)
        || typeof range.candidateKey !== "string" || typeof range.start !== "string" || typeof range.end !== "string"
        || typeof value.input.overwriteEnd !== "string") return null;
    return value;
  } catch {
    return null;
  }
}

export function useSourceRangeDraft(memberTaskScope: string | null) {
  const key = memberTaskScope && `source-range-draft:${memberTaskScope}`;
  const [entry, setEntry] = useState(() => ({ key, value: readDraft(key), storageError: false }));
  const current = entry.key === key ? entry : { key, value: readDraft(key), storageError: false };
  if (entry.key !== key) setEntry(current);
  function save(value: SourceRangeDraft | null) {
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
