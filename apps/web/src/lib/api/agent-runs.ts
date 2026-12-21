import { request } from "./transport";
import type { AgentRunHomeProjection, AgentRunTrajectory } from "../types/agent-runs";

export function getAgentRunHome(limit = 8): Promise<AgentRunHomeProjection> {
  return request<AgentRunHomeProjection>(`/api/agent-runs/home?limit=${limit}`);
}

export function getAgentRunTrajectory(runId: string): Promise<AgentRunTrajectory> {
  return request<AgentRunTrajectory>(`/api/agent-runs/${encodeURIComponent(runId)}/trajectory`);
}

export function reconcileAgentRun(runId: string): Promise<AgentRunTrajectory> {
  return request<AgentRunTrajectory>(`/api/agent-runs/${encodeURIComponent(runId)}/reconcile`, { method: "POST" });
}
