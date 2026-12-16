import { API_BASE, ApiRequestError, authorizedFetch } from "./transport";

export type LlmConnection = {
  connection_id: string;
  provider: string;
  base_url: string;
  model: string;
  revision: string;
  configured: boolean | null;
};

export type LlmConnectionProvider = "deepseek" | "minimax";

export type LlmConnectionUpdate =
  | {
    action: "save";
    provider: LlmConnectionProvider;
    expected_revision: string | null;
    model?: string;
    base_url?: string;
    api_key?: string;
  }
  | { action: "delete"; provider: LlmConnectionProvider; expected_revision: string };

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
