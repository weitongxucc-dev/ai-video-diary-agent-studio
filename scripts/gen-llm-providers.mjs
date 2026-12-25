#!/usr/bin/env node
// Regenerate apps/web/src/lib/llm-providers.generated.ts from the pinned Pi
// static chat model catalog. Model lists are the single source derived from
// Pi; provider metadata (id/label/baseUrl/helper) lives here as business
// configuration, mirroring app.assistant.provider_catalog's built-in table.
//
// Usage:
//   node scripts/gen-llm-providers.mjs                 # live Pi snapshot
//   node scripts/gen-llm-providers.mjs --check         # fail if drifted
//   node scripts/gen-llm-providers.mjs --snapshot F    # offline, fixed snapshot

import { execFileSync } from "node:child_process";
import { existsSync, readFileSync, readdirSync, realpathSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { basename, dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const TARGET = join(ROOT, "apps", "web", "src", "lib", "llm-providers.generated.ts");
const CATALOG = join(ROOT, "apps", "api", "agent_runtime", "pi-model-catalog.mjs");

// App provider id -> Pi catalog provider id. Aggregators, local runtimes and
// the manual custom slot have no Pi directory and keep an empty model list.
// Keep in sync with _APP_PROVIDER_TO_PI in
// apps/api/app/assistant/pi_model_catalog.py.
const APP_TO_PI = {
  minimax: "minimax",
  deepseek: "deepseek",
  openai: "openai",
  openrouter: "openrouter",
  gemini: "google",
  anthropic: "anthropic",
  moonshot: "moonshotai-cn",
  mistral: "mistral",
  groq: "groq",
  together: "together",
  fireworks: "fireworks",
  xai: "xai",
};

const PROVIDERS = [
  { id: "minimax", label: "MiniMax", baseUrl: "https://api.minimax.cn/v1", flagship: "MiniMax-M3" },
  { id: "deepseek", label: "DeepSeek", baseUrl: "https://api.deepseek.com", flagship: "deepseek-flash" },
  { id: "openai", label: "OpenAI", baseUrl: "https://api.openai.com/v1", flagship: "gpt-6.3-astra" },
  { id: "gemini", label: "Google Gemini", baseUrl: "https://generativelanguage.googleapis.com/v1beta/openai", flagship: "gemini-2.5-pro", helper: "使用 Gemini 的 OpenAI 兼容入口。" },
  { id: "qwen", label: "通义千问 · DashScope", baseUrl: "https://dashscope.aliyuncs.com/compatible-mode/v1", helper: "可按地域把连接地址改为对应的 DashScope 兼容入口。" },
  { id: "moonshot", label: "Moonshot · Kimi", baseUrl: "https://api.moonshot.cn/v1", flagship: "kimi-k3.1-pro" },
  { id: "zhipu", label: "智谱 · GLM", baseUrl: "https://open.bigmodel.cn/api/paas/v4" },
  { id: "baichuan", label: "百川智能", baseUrl: "https://api.baichuan-ai.com/v1" },
  { id: "openrouter", label: "OpenRouter", baseUrl: "https://openrouter.ai/api/v1", flagship: "openai/gpt-6.3-astra", helper: "通过一个兼容入口切换多个模型供应商。" },
  { id: "anthropic", label: "Anthropic · Claude", baseUrl: "https://api.anthropic.com/v1", flagship: "claude-opus-4-6", helper: "Anthropic Messages 协议入口，当前保存配置不会发起请求。" },
  { id: "hunyuan", label: "腾讯混元", baseUrl: "https://api.hunyuan.cloud.tencent.com/v1" },
  { id: "siliconflow", label: "硅基流动", baseUrl: "https://api.siliconflow.cn/v1" },
  { id: "groq", label: "Groq", baseUrl: "https://api.groq.com/openai/v1", flagship: "openai/gpt-oss-120b" },
  { id: "together", label: "Together AI", baseUrl: "https://api.together.xyz/v1", flagship: "deepseek-ai/DeepSeek-V4.1-Flash" },
  { id: "mistral", label: "Mistral AI", baseUrl: "https://api.mistral.ai/v1", flagship: "mistral-large-4" },
  { id: "fireworks", label: "Fireworks AI", baseUrl: "https://api.fireworks.ai/inference/v1", flagship: "accounts/fireworks/models/qwen4-max" },
  { id: "xai", label: "xAI · Grok", baseUrl: "https://api.x.ai/v1", flagship: "grok-4.7" },
  { id: "cohere", label: "Cohere", baseUrl: "https://api.cohere.com/compatibility/v1" },
  { id: "perplexity", label: "Perplexity", baseUrl: "https://api.perplexity.ai" },
  { id: "ollama", label: "Ollama（本机）", baseUrl: "http://127.0.0.1:11434/v1", apiKeyOptional: true, helper: "需要本机 Ollama 已启动并提供对应模型。" },
  { id: "lmstudio", label: "LM Studio（本机）", baseUrl: "http://127.0.0.1:1234/v1", apiKeyOptional: true, helper: "模型名称以 LM Studio 当前加载的模型为准。" },
  { id: "custom", label: "自定义兼容接口", baseUrl: "", apiKeyOptional: true, helper: "连接地址需要提供 OpenAI Chat Completions 兼容接口。" },
];

function findPiExecutable() {
  const configured = process.env.AI_VIDEO_DIARY_PI_EXECUTABLE;
  if (configured && existsSync(configured)) return configured;
  const fromPath = process.env.PATH.split(":").map(dir => join(dir, "pi")).find(existsSync);
  if (fromPath) return fromPath;
  const managed = join(homedir(), ".pi", "agent", "bin", "pi");
  if (existsSync(managed)) return managed;
  const nvm = join(homedir(), ".nvm", "versions", "node");
  const candidates = [];
  try {
    for (const version of readdirSync(nvm).sort().reverse()) {
      const candidate = join(nvm, version, "bin", "pi");
      if (existsSync(candidate)) candidates.push(candidate);
    }
  } catch {}
  return candidates[0] ?? null;
}

async function sdkModuleFor(pi) {
  const launcher = realpathSync(pi);
  let current = dirname(launcher);
  while (true) {
    if (basename(current) === "pi-coding-agent" && basename(dirname(current)) === "@earendil-works") {
      const module = join(current, "dist", "index.js");
      if (existsSync(module)) return module;
    }
    const parent = dirname(current);
    if (parent === current) break;
    current = parent;
  }
  if (basename(launcher) === "pi" && basename(dirname(launcher)) === "bin") {
    const install = join(dirname(dirname(launcher)), "install");
    const { PI_VERSION } = await import(pathToFileURL(CATALOG));
    try {
      const version = readFileSync(join(install, "current-version"), "utf8").trim();
      if (version === PI_VERSION) {
        const module = join(install, "releases", version, "node_modules", "@earendil-works", "pi-coding-agent", "dist", "index.js");
        if (existsSync(module)) return module;
      }
    } catch {}
  }
  return null;
}

async function loadSnapshot({ snapshotFile, sdkModule }) {
  if (snapshotFile) {
    return JSON.parse(readFileSync(resolve(ROOT, snapshotFile), "utf8"));
  }
  const module = sdkModule ?? await sdkModuleFor(findPiExecutable());
  if (!module) {
    throw new Error("Pi SDK module not found; install Pi 1.10.0 or pass --snapshot <file>.");
  }
  const { staticChatModels } = await import(pathToFileURL(CATALOG));
  return staticChatModels(module);
}

function modelIdsFor(provider, entries) {
  const seen = new Set();
  const ids = [];
  for (const entry of entries) {
    if (entry.provider === provider && !seen.has(entry.id)) {
      seen.add(entry.id);
      ids.push(entry.id);
    }
  }
  return ids;
}

function orderModelIds(ids, flagship) {
  if (flagship && ids.includes(flagship)) {
    return [flagship, ...ids.filter(id => id !== flagship)];
  }
  return ids;
}

function quote(value) {
  return JSON.stringify(value);
}

function renderProvider(provider, modelIds) {
  const lines = [`  {`, `    id: ${quote(provider.id)},`, `    label: ${quote(provider.label)},`,
    `    baseUrl: ${quote(provider.baseUrl)},`];
  if (modelIds.length === 0) {
    lines.push("    models: [],");
  } else {
    lines.push("    models: [");
    for (const id of modelIds) lines.push(`      ${quote(id)},`);
    lines.push("    ],");
  }
  if (provider.apiKeyOptional) lines.push("    apiKeyOptional: true,");
  if (provider.helper) lines.push(`    helper: ${quote(provider.helper)},`);
  lines.push("  },");
  return lines.join("\n");
}

function render(entries) {
  const providers = PROVIDERS.map(provider => {
    const piProvider = APP_TO_PI[provider.id];
    const modelIds = piProvider ? orderModelIds(modelIdsFor(piProvider, entries), provider.flagship) : [];
    return renderProvider(provider, modelIds);
  });
  return `// @generated by scripts/gen-llm-providers.mjs — do not edit by hand.
// Model lists mirror the pinned Pi static chat model catalog at generation
// time. Regenerate with \`node scripts/gen-llm-providers.mjs\`.
export type LlmProviderPreset = {
  id: string;
  label: string;
  baseUrl: string;
  models: string[];
  apiKeyOptional?: boolean;
  helper?: string;
};

/**
 * Provider presets are connection starters, not availability claims.
 *
 * The catalog includes every provider registered by the backend, including
 * providers whose runtime protocol still needs a native adapter. Users can
 * replace the endpoint and model when a region or account uses a different
 * host. Saving a preset never contacts the provider.
 *
 * Model lists mirror the pinned Pi catalog; providers without a built-in Pi
 * directory (aggregators, local runtimes and the custom slot) leave the model
 * list empty for manual entry.
 */
export const LLM_PROVIDER_PRESETS: readonly LlmProviderPreset[] = [
${providers.join("\n")}
];
`;
}

function parseArgs(argv) {
  const args = { check: false, snapshotFile: null, sdkModule: null };
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === "--check") args.check = true;
    else if (argv[i] === "--snapshot" && argv[i + 1]) args.snapshotFile = argv[++i];
    else if (argv[i] === "--sdk-module" && argv[i + 1]) args.sdkModule = argv[++i];
  }
  return args;
}

const args = parseArgs(process.argv.slice(2));
const entries = await loadSnapshot(args);
const output = render(entries);
const current = existsSync(TARGET) ? readFileSync(TARGET, "utf8") : null;

if (args.check) {
  if (output !== current) {
    process.stderr.write("llm-providers.generated.ts is out of date; run `node scripts/gen-llm-providers.mjs`.\n");
    process.exit(1);
  }
  process.stdout.write("llm-providers.generated.ts is up to date.\n");
} else {
  writeFileSync(TARGET, output, "utf8");
  process.stdout.write(`Wrote ${TARGET}\n`);
}
