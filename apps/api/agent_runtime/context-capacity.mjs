import { readFile } from "node:fs/promises";
import { pathToFileURL } from "node:url";
import { creationRuntimeProvider, creationSessionSettings, loadCreationSdk } from "./session.mjs";
import { capacityMeasurementRuntime } from "./pi-model-catalog.mjs";

function validAssistant(message) {
  return message?.role === "assistant" && ["stop", "length", "toolUse"].includes(message.stopReason)
    && ["totalTokens", "input", "output", "cacheRead", "cacheWrite"]
      .some(key => Number.isSafeInteger(message.usage?.[key]) && message.usage[key] > 0);
}

export function lastContextSource(manager) {
  return manager.getBranch().findLast(entry => entry.type === "message" && validAssistant(entry.message));
}

export async function inspectContext({ modulePath, cwd, sessionDir, sessionId, measurementModel, contextBeforeEntryId }) {
  const sdk = await loadCreationSdk(modulePath);
  const path = sdk.SessionManager.findById(cwd, sessionId, sessionDir);
  if (!path) return {};
  const contents = await readFile(path, "utf8");
  const entries = sdk.parseSessionEntries(contents);
  if (entries.length !== contents.split("\n").filter(line => line.trim()).length
      || entries[0]?.type !== "session" || entries[0].id !== sessionId) {
    throw new Error("原对话历史无法核实。");
  }
  // Pi can append missing metadata when opening a legacy session. The read
  // path projects the original entries in memory, including native compactions.
  const manager = sdk.SessionManager.inMemory(cwd, undefined, entries);
  const branch = manager.getBranch();
  const source = lastContextSource(manager);
  const afterCompaction = branch.findLastIndex(entry => entry.type === "compaction" || entry.type === "context_edit");
  const current = branch.indexOf(source) > afterCompaction;
  const afterOriginal = contextBeforeEntryId === undefined ? -1 : branch.findIndex(entry => entry.id === contextBeforeEntryId);
  const next = afterOriginal < 0 ? undefined : branch[afterOriginal + 1];
  const result = {
    before_entry_id: manager.getLeafId(),
    source_entry_id: source?.id ?? null,
    compactable: false,
    compaction_entry_id: next?.type === "compaction" && next.parentId === contextBeforeEntryId ? next.id : null,
    compaction_at: next?.type === "compaction" ? next.timestamp : null,
    usage: null,
  };
  if (!measurementModel || !current || !source) return result;
  const settingsManager = creationSessionSettings(sdk);
  if (branch.some(entry => entry.type === "thinking_level_change")) {
    // Pi 1.10.0's root exports the execution helper. AgentSession's pure
    // preparation helper lives in this version-checked package module.
    const { prepareCompaction } = await import(new URL("./core/compaction/compaction.js", pathToFileURL(modulePath)));
    const model = { id: measurementModel.id, provider: creationRuntimeProvider(measurementModel.provider) };
    // Preparation uses keepRecentTokens, which the live session policy preserves.
    // The policy's model-window reserve only affects when automatic compaction runs.
    result.compactable = Boolean(prepareCompaction(branch, settingsManager.getCompactionSettings(model)));
  }
  if (source.message.model !== measurementModel.id) return result;
  const measurement = await capacityMeasurementRuntime(modulePath, sdk, measurementModel);
  if (!measurement) return result;
  const resourceLoader = new sdk.DefaultResourceLoader({
    cwd, agentDir: cwd, settingsManager, noExtensions: true, noSkills: true,
    noContextFiles: true, noPromptTemplates: true, noThemes: true,
  });
  await resourceLoader.reload();
  const { session } = await sdk.createAgentSession({
    cwd, agentDir: cwd, settingsManager, sessionManager: manager, resourceLoader,
    ...measurement, noTools: "builtin", tools: [],
  });
  try {
    const usage = session.getContextUsage();
    if (Number.isSafeInteger(usage?.tokens) && usage.tokens > 0 && Number.isSafeInteger(usage.contextWindow)
        && usage.contextWindow > 0 && Number.isFinite(usage.percent)) {
      result.usage = { tokens: usage.tokens, context_window: usage.contextWindow, percent: usage.percent };
    }
    return result;
  } finally {
    session.dispose();
  }
}
