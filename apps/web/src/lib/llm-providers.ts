import type { RuntimeSettings } from "./types/runtime";
import { LLM_PROVIDER_PRESETS, type LlmProviderPreset } from "./llm-providers.generated";

export { LLM_PROVIDER_PRESETS, type LlmProviderPreset } from "./llm-providers.generated";

export type AssistantSendAccess = "configured" | "first-send" | "blocked";

// A cold settings read projects prior credential observations without resolving a key.
export function assistantSendAccess(runtime: RuntimeSettings): AssistantSendAccess {
  const fields = runtime.settings;
  const cause = fields?.find(row => row.name === "LLM_SERVICE_CAUSE")?.value;
  if (cause === "credential_unavailable") return "blocked";
  if (runtime.status.llm.configured) return "configured";
  if (cause === "credential_unknown" && ["LLM_PROVIDER", "LLM_BASE_URL", "LLM_MODEL"].every(name =>
    fields?.some(row => row.name === name && row.configured && row.value?.trim())
  )) return "first-send";
  return "blocked";
}

export function llmProviderPreset(provider: string): LlmProviderPreset {
  return LLM_PROVIDER_PRESETS.find((item) => item.id === provider) ?? LLM_PROVIDER_PRESETS.at(-1)!;
}
