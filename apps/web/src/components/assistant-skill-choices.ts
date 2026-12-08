"use client";

import { useEffect, useState } from "react";

type CatalogSkill = {
  name: string;
  status: string;
  entrypoints: string[];
  runtime_requirements?: { label?: string; skill_version?: string; status_reason?: string };
};

export type AssistantSkillChoice = {
  name: string;
  label: string;
  version: string | null;
  reason: string | null;
};

export function displaySkillVersion(version: string) {
  return version.startsWith("sha256:") ? `内容版 ${version.slice(7, 19)}` : version;
}

export function useAssistantSkillChoices(open: boolean) {
  const [choices, setChoices] = useState<AssistantSkillChoice[]>([]);
  const [error, setError] = useState(false);
  const [loading, setLoading] = useState(false);
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    setError(false);
    setLoading(true);
    void fetch("/api/editing-resource-catalog?category=skills", { signal: controller.signal })
      .then(async response => {
        if (!response.ok) throw new Error("技能目录读取失败");
        const { resources } = await response.json() as { resources: CatalogSkill[] };
        setChoices(resources.map(skill => {
          const requirements = skill.runtime_requirements;
          const version = requirements?.skill_version ?? null;
          return {
            name: skill.name,
            label: requirements?.label ?? skill.name,
            version,
            reason: skill.status === "connected" && skill.entrypoints.includes("read_creation_skill") && version
              ? null : requirements?.status_reason ?? "此技能当前仅供参考。",
          };
        }));
      }).catch(() => {
        if (!controller.signal.aborted) { setChoices([]); setError(true); }
      }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [open]);
  return { choices, error, loading };
}
