import type { TaskLlmConnectionBinding } from "../types/assistant";
import { creationPlanRequest } from "./creation-transport";

export type ContextCompaction = {
  request_id: string;
  status: "running" | "completed" | "failed" | "unknown";
  message?: string;
};

export type ContextCapacity = {
  usage: { tokens: number; context_window: number; percent: number } | null;
  busy: boolean;
  can_compact: boolean;
  binding_unavailable?: boolean;
  compaction: ContextCompaction | null;
};

function contextPath(conversationId: string) {
  return `/api/assistant/conversations/${encodeURIComponent(conversationId)}/context`;
}

export function getContextCapacity(conversationId: string, binding?: TaskLlmConnectionBinding, signal?: AbortSignal) {
  const query = binding ? `?${new URLSearchParams({ binding: JSON.stringify(binding) })}` : "";
  return creationPlanRequest<ContextCapacity>(`${contextPath(conversationId)}${query}`, { signal });
}

export function startContextCompaction(conversationId: string, requestId: string, binding: TaskLlmConnectionBinding) {
  return creationPlanRequest<ContextCompaction>(`${contextPath(conversationId)}/compactions`, {
    method: "POST", body: JSON.stringify({ request_id: requestId, binding }),
  });
}

export function getLatestContextCompaction(conversationId: string, signal?: AbortSignal) {
  return creationPlanRequest<ContextCompaction | null>(`${contextPath(conversationId)}/compactions`, { signal });
}

export function getContextCompaction(conversationId: string, requestId: string) {
  return creationPlanRequest<ContextCompaction>(`${contextPath(conversationId)}/compactions/${encodeURIComponent(requestId)}`);
}
