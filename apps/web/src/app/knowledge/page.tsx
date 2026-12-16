"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { type KnowledgeItem, listKnowledgeItems, sourceErrorMessage } from "@/lib/source-api";
import { WorkspaceRoute } from "@/components/workbench/WorkspaceRoute";
import { useWorkspacePage } from "@/components/workbench/context";
import { KnowledgeWorkspace } from "./KnowledgeWorkspace";

export default function KnowledgePage() {
  return <WorkspaceRoute label="知识库"><KnowledgePageContent/></WorkspaceRoute>;
}

function KnowledgePageContent() {
  const active = useWorkspacePage()?.active ?? true;
  const [items, setItems] = useState<KnowledgeItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const latestRequest = useRef(0);
  const refresh = useCallback(async () => {
    const request = ++latestRequest.current;
    setLoading(true); setError(null);
    try {
      const response = await listKnowledgeItems();
      if (request !== latestRequest.current) return;
      setItems(response.items);
    } catch (cause) {
      if (request !== latestRequest.current) return;
      setError(sourceErrorMessage(cause, "暂时无法读取知识库，请重新读取。"));
    } finally { if (request === latestRequest.current) setLoading(false); }
  }, []);
  useEffect(() => {
    if (!active) return;
    void refresh();
    return () => { latestRequest.current += 1; };
  }, [active, refresh]);
  return <KnowledgeWorkspace error={error} items={items} loading={loading} onRefresh={() => void refresh()} />;
}
