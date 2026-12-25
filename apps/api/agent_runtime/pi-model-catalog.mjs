import { findPackageJSON } from "node:module";
import { readFile } from "node:fs/promises";
import { pathToFileURL } from "node:url";

export const PI_VERSION = "1.10.0";
const AI = "@earendil-works/pi-ai";
const ANTHROPIC_ORIGIN = "https://api.anthropic.com";
const ANTHROPIC_VERSIONED_BASE = `${ANTHROPIC_ORIGIN}/v1`;

function isOfficialMessages(provider, api) {
  return provider === "anthropic" && api === "anthropic-messages";
}

export function piTransportModel(model) {
  if (isOfficialMessages(model.provider, model.api) && model.baseUrl.replace(/\/+$/, "") === ANTHROPIC_VERSIONED_BASE) {
    return { ...model, baseUrl: ANTHROPIC_ORIGIN };
  }
  return model;
}

async function loadCatalog(sdkModule) {
  // Resolve from the selected SDK, not the application's working directory.
  // Node 22 requires a flag for import.meta.resolve with a parent URL; read
  // the installed package's public import exports without changing host flags.
  const path = findPackageJSON(AI, pathToFileURL(sdkModule));
  if (!path) throw new Error("Pi model package is missing");
  const manifest = JSON.parse(await readFile(path, "utf8"));
  if (manifest.name !== AI || manifest.version !== PI_VERSION) throw new Error("Unexpected Pi model package");
  const resolveExport = (key, wildcard) => {
    const entry = manifest.exports[key]?.import;
    if (typeof entry !== "string" || !entry.startsWith("./")) throw new Error("Pi ESM export is missing");
    return new URL(wildcard ? entry.replace("*", wildcard) : entry, pathToFileURL(path)).href;
  };
  const [catalog, models] = await Promise.all([
    import(resolveExport("./providers/*", "all")), import(resolveExport("./models")),
  ]);
  return { ...catalog, getSupportedThinkingLevels: models.getSupportedThinkingLevels,
    importCore: () => import(resolveExport(".")) };
}

export async function staticChatModels(sdkModule) {
  const { getBuiltinProviders, getBuiltinModels, getSupportedThinkingLevels } = await loadCatalog(sdkModule);
  return getBuiltinProviders().flatMap(provider => getBuiltinModels(provider).map(model => {
    const baseUrl = model.baseUrl.replace(/\/+$/, "");
    return {
      provider, id: model.id, name: model.name, api: model.api, base_url: baseUrl,
      ...(isOfficialMessages(provider, model.api) && baseUrl === ANTHROPIC_ORIGIN
        ? { base_url_alias: ANTHROPIC_VERSIONED_BASE } : {}),
      thinking_levels: model.reasoning ? getSupportedThinkingLevels(model) : [],
      cost: model.cost ?? null,
      context_window: model.contextWindow ?? null,
    };
  }));
}

export async function capacityMeasurementRuntime(sdkModule, sdk, target) {
  const { getBuiltinModels, importCore } = await loadCatalog(sdkModule);
  const api = target.provider === "anthropic" ? "anthropic-messages" : "openai-completions";
  const endpoint = piTransportModel({ ...target, api }).baseUrl.replace(/\/+$/, "");
  const model = getBuiltinModels(target.provider).find(candidate => candidate.id === target.id && candidate.api === api
    && (candidate.baseUrl.replace(/\/+$/, "") === endpoint
      || (target.provider === "minimax" && ["https://api.minimax.cn/v1", "https://api.minimax.io/v1"].includes(endpoint))));
  if (!model?.contextWindow) return null;
  const { InMemoryCredentialStore } = await importCore();
  const modelRuntime = await sdk.ModelRuntime.create({
    modelsPath: null, credentials: new InMemoryCredentialStore(), allowModelNetwork: false,
  });
  return { model, modelRuntime };
}

export async function exactThinkingModel(sdkModule, provider, configured, level) {
  const { getBuiltinModels, getSupportedThinkingLevels } = await loadCatalog(sdkModule);
  const transportBase = piTransportModel(configured).baseUrl.replace(/\/+$/, "");
  const exact = getBuiltinModels(provider).find(model => model.id === configured.id && model.api === configured.api
    && model.baseUrl.replace(/\/+$/, "") === transportBase);
  if (!exact?.reasoning || !getSupportedThinkingLevels(exact).includes(level)) {
    throw new Error("当前连接不支持所选的思考强度，请重新选择。");
  }
  const bound = { ...configured, reasoning: exact.reasoning, thinkingLevelMap: exact.thinkingLevelMap };
  if (isOfficialMessages(provider, exact.api)) {
    // The level map alone does not select the Anthropic adapter's wire format.
    bound.compat = { ...configured.compat, forceAdaptiveThinking: exact.compat?.forceAdaptiveThinking,
      supportsMidConvoEffort: exact.compat?.supportsMidConvoEffort };
  }
  return bound;
}
