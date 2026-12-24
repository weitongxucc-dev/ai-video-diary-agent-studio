import type { TaskLlmThinkingLevel } from "../types/assistant";
import { API_BASE, ApiRequestError, authorizedFetch } from "./transport";

export type LlmConnectionModel = {
  id: string;
  name: string | null;
  thinking_levels: TaskLlmThinkingLevel[];
};

export type LlmConnection = {
  connection_id: string;
  provider: string;
  base_url: string;
  model: string;
  revision: string;
  configured: boolean | null;
  thinking_levels?: string[];
  models?: LlmConnectionModel[];
  directory_available?: boolean;
};

export type LlmConnectionProvider = "deepseek" | "minimax";

export type LlmConnectionUpdate =
  | {
    action: "save";
    provider: LlmConnection["provider"];
    expected_revision: string | null;
    model?: string;
    additional_models?: string[];
    base_url?: string;
    api_key?: string;
  }
  | { action: "delete"; provider: LlmConnection["provider"]; expected_revision: string };

export class LlmRecoveryRequired extends ApiRequestError {
  constructor() {
    super(409, "上次保存未能确认。请重新填写密钥并保存，或移除这项连接。");
  }
}

async function requestConnections(init: RequestInit): Promise<{ items: LlmConnection[] }> {
  const response = await authorizedFetch(`${API_BASE}/api/settings/llm-connections`, init);
  if (response.status === 409) {
    const payload = await response.json().catch(() => null);
    if (payload?.detail?.error === "llm_connection_recovery_required") throw new LlmRecoveryRequired();
  }
  if (!response.ok) {
    throw new ApiRequestError(response.status, "暂时无法核对额外连接。");
  }
  const result = await response.json().catch(() => null);
  if (!Array.isArray(result?.items)) throw new Error("暂时无法核对额外连接。");
  return result;
}

export function listLlmConnections(signal?: AbortSignal): Promise<{ items: LlmConnection[] }> {
  return requestConnections({ signal });
}

export function updateLlmConnection(input: LlmConnectionUpdate, signal?: AbortSignal): Promise<{ items: LlmConnection[] }> {
  return requestConnections({
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
    signal,
  });
}

type LlmModelDirectory = Pick<LlmConnection, "connection_id" | "revision"> & { models: string[] };

export async function readLlmConnectionModels(
  connection: Pick<LlmConnection, "connection_id" | "revision" | "model">,
  signal?: AbortSignal,
): Promise<LlmModelDirectory> {
  const { connection_id, revision, model } = connection;
  const response = await authorizedFetch(`${API_BASE}/api/settings/llm-connections/models`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ connection_id, revision, model }),
    signal,
  });
  const result = await response.json().catch(() => null);
  if (response.status === 409 && result?.detail?.error === "llm_connection_recovery_required") {
    throw new LlmRecoveryRequired();
  }
  if (!response.ok) throw new ApiRequestError(response.status, "暂时无法读取模型目录。");
  if (result?.connection_id !== connection_id || result.revision !== revision || !Array.isArray(result.models)
      || !result.models.every((name: unknown) => typeof name === "string" && name.trim())) {
    throw new Error("暂时无法核对模型目录。");
  }
  return { connection_id, revision, models: result.models };
}
