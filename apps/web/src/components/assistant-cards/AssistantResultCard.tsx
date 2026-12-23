"use client";

import type { ReactNode } from "react";
import { Check, Clapperboard, FileText, Layers2 } from "lucide-react";
import { Button } from "../ui/button";

export type AssistantResultCardData = {
  kind: "version" | "clip" | "script" | "narration";
  title: string;
  facts?: string;
  action?: { label: string; open: (trigger: HTMLButtonElement) => void; expanded?: boolean };
};

const icons = {version: Layers2, clip: Clapperboard, script: FileText, narration: Check};

export function AssistantResultCard({ data, children }: { data: AssistantResultCardData; children?: ReactNode }) {
  const Icon = icons[data.kind];
  return <section className="assistant-card assistant-delivery-card" data-assistant-card="result" aria-label={data.title}>
    <div className="assistant-card-heading"><Icon aria-hidden="true"/><div><h3>{data.title}</h3>{data.facts ? <p>{data.facts}</p> : null}</div></div>
    {data.action ? <div className="assistant-card-actions"><Button type="button" className="assistant-card-primary"
      aria-expanded={data.action.expanded} onClick={event => data.action?.open(event.currentTarget)}>{data.action.label}</Button></div> : null}
    {children}
  </section>;
}
