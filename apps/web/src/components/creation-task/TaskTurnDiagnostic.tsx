"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { getAssistantConversation } from "@/lib/api";
import type { AssistantConversation, AssistantConversationTurn } from "@/lib/types";
import { AssistantTurnDiagnostics } from "../AssistantTurnExecutionRecord";
import { HomeCardDialog } from "../HomeCardDialog";
import { useWorkspacePage, useWorkspaceSearchParams } from "../workbench/context";
import { originalProductionJobForDiagnostics } from "./assistant-result-location";
import { clearTaskTurnDiagnosticTarget, taskTurnDiagnosticTarget } from "./task-turn-diagnostic-location";
import { OriginalJobDetails } from "./TaskJobProgress";

type Target = NonNullable<ReturnType<typeof taskTurnDiagnosticTarget>>;
type WorkScope = { taskId: string; workspaceId: string };

export function TaskTurnDiagnostic({ taskId, workspaceId }: WorkScope) {
  const search = useWorkspaceSearchParams();
  const page = useWorkspacePage();
  const router = useRouter();
  const target = taskTurnDiagnosticTarget(search);
  if (!target || page?.active === false) return null;
  function close() {
    const query = clearTaskTurnDiagnosticTarget(search);
    router.replace(`/tasks/${encodeURIComponent(taskId)}${query ? `?${query}` : ""}`, { scroll: false });
  }
  return <HomeCardDialog kind="detail" title="原对话与作业" onClose={close}>
    <SavedTurn key={JSON.stringify([workspaceId, taskId, target.conversationId, target.turnId])}
      {...target} taskId={taskId} workspaceId={workspaceId}/>
  </HomeCardDialog>;
}

function SavedTurn({ conversationId, turnId, taskId, workspaceId }: Target & WorkScope) {
  const [receipt, setReceipt] = useState<{ conversation: AssistantConversation; turn: AssistantConversationTurn } | "unavailable" | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    void getAssistantConversation(conversationId, controller.signal).then(conversation => {
      if (controller.signal.aborted) return;
      const turn = conversation.turns.find(item => item.id === turnId && item.sequence > 0);
      setReceipt(conversation.id === conversationId && conversation.workspace_id === workspaceId
        && conversation.scope_kind === "task" && conversation.scope_id === taskId && turn
        ? { conversation, turn } : "unavailable");
    }).catch(() => {
      if (!controller.signal.aborted) setReceipt("unavailable");
    });
    return () => controller.abort();
  }, [conversationId, turnId, taskId, workspaceId]);

  if (receipt === null) return <p role="status">正在读取原对话…</p>;
  if (receipt === "unavailable") return <p role="alert">无法读取此作品的原轮次，请核对作品和当前成员权限。</p>;
  const { conversation, turn } = receipt;
  const originalJob = originalProductionJobForDiagnostics(conversation, turnId);
  return <>
    <h3>{conversation.title} · 第 {turn.sequence} 轮</h3>
    {turn.user_message.trim() !== conversation.title.trim() && turn.user_message && <p>{turn.user_message}</p>}
    {originalJob ? <OriginalJobDetails target={originalJob} diagnostics/>
      : <p>本轮没有可核验的原制作作业记录。</p>}
    <AssistantTurnDiagnostics turn={turn} conversationId={conversationId} originalJob={originalJob}
      model={null} hasPublicTools={turn.events.some(event => event.type === "tool_start" || event.type === "tool_end")}/>
  </>;
}
