import type { LlmConnection } from "@/lib/api/llm-connections";
import { thinkingLevels } from "@/lib/dialog-preferences";
import { llmProviderPreset } from "@/lib/llm-providers";
import type { AssistantDefaultLlm, TaskLlmThinkingLevel } from "@/lib/types/assistant";

export type DialogModelOption = {
  key: string;
  connection_id: string;
  provider: string;
  model: string;
  name: string;
  revision: string | null;
  configured: boolean | null;
  thinkingLevels: TaskLlmThinkingLevel[];
};

export const thinkingLevelLabel: Record<TaskLlmThinkingLevel, string> = {
  off: "关闭", minimal: "极低", low: "低", medium: "中", high: "高", xhigh: "很高", max: "最高",
};

export function supportedThinkingLevels(advertised?: readonly string[]) {
  return Array.isArray(advertised) ? thinkingLevels.filter(level => advertised.includes(level)) : [];
}

export function providerLabel(id?: string) {
  if (!id) return "默认连接";
  const preset = llmProviderPreset(id);
  return preset.id === "custom" ? "已保存连接" : preset.label;
}

function modelKey(connection: string, provider: string, model: string) {
  return JSON.stringify([connection, provider, model]);
}

export function workspaceModelOption(capability: AssistantDefaultLlm | null | undefined): DialogModelOption | null {
  if (!capability?.model || !capability.provider) return null;
  const { model, provider } = capability;
  const revision = capability.connection_id === "default" ? capability.revision || null : null;
  return {
    key: modelKey("default", provider, model), connection_id: "default", provider, model,
    name: capability.name || model, revision, configured: capability.configured === true ? true : null,
    thinkingLevels: revision ? supportedThinkingLevels(capability.thinking_levels) : [],
  };
}

export function connectionModelOptions(items: LlmConnection[]): DialogModelOption[] {
  return items.flatMap(item => {
    if (!item.connection_id || !item.provider || !item.revision || item.connection_id === "default" || item.configured === false) return [];
    // Older responses advertised only the primary saved model and its levels.
    const models = item.models ?? [{ id: item.model, name: null, thinking_levels: item.thinking_levels }];
    return models.filter(model => typeof model.id === "string" && model.id.trim()).map(model => ({
      key: modelKey(item.connection_id, item.provider, model.id), connection_id: item.connection_id,
      provider: item.provider, model: model.id, name: model.name || model.id, revision: item.revision,
      configured: item.configured, thinkingLevels: supportedThinkingLevels(model.thinking_levels),
    }));
  });
}
