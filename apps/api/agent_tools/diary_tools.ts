// Public host/Pi entry. A process has one explicitly assembled trusted session;
// capability caches, task-read facts and action guards have separate owners.
import {compactTaskCodemodePrompt, currentProductToolScope, taskToolNeedsDiscovery} from './controlled_codemode.ts';
import {discoveryToolName, hasRequiredToolBinding, isInputBoundTool, projectToolDeclarations, registerScopedToolSearch,
  workspaceToolNeedsDiscovery, type DiscoveryOptions} from './tool_discovery.ts';
import {createDiaryTools} from './diary/runtime.ts';
import {readAgentContext} from './diary/trusted-context.ts';
import type {ToolRegistrar} from './diary/contracts.ts';
import {needsEditDirection, type HostBusinessCall} from './diary/transport.ts';

export {compactTaskCodemodePrompt, createDiaryTools};

let activeRuntime: ReturnType<typeof createDiaryTools> | undefined;
function runtime() {
  return activeRuntime ??= createDiaryTools(process.env);
}

export function typedRequestId(turn: string, call: string) { return runtime().typedRequestId(turn, call); }
export async function readTaskEditCapabilities() { return runtime().readTaskEditCapabilities(); }
export async function readMediaScriptCapabilities() { return runtime().readMediaScriptCapabilities(); }
export async function readMediaScriptToolCapabilities() { return runtime().readMediaScriptToolCapabilities(); }
export async function readCreatorMemoryFacts() { return runtime().readCreatorMemoryFacts(); }
export async function readCurrentTaskFacts() { return runtime().readCurrentTaskFacts(); }
/** One product tool binding per SDK session; rebind only after a verified input. */
export function createDiaryExtension(
  environment: Record<string, string | undefined>, businessCall?: HostBusinessCall, toolNames?: ReadonlySet<string>,
  discovery?: DiscoveryOptions,
) {
  const declarations = readAgentContext(environment);
  const initialRuntime = createDiaryTools(environment, declarations, businessCall);
  const allowed = discovery ? new Set(toolNames) : undefined;
  const registered = new Set<string>();
  const onDemandTools = new Set<string>();
  const loaded = new Set<string>();
  const inputBoundDirectTools = new Set<string>();
  let api: ToolRegistrar;
  let activeTools = new Map<string, any>();
  const ownsSearch = () => discovery?.mode === 'tool_search' && onDemandTools.size > 0;
  const hasSearch = () => ownsSearch() && [...onDemandTools].some(name => activeTools.has(name));
  function initialActiveToolNames(names: string[]) {
    if (!discovery) return names.filter(name => !onDemandTools.has(name));
    const keepNonProduct = names.filter(name => !registered.has(name) && (!ownsSearch() || name !== discoveryToolName));
    // Pi snapshots executable tools and their declarations before input
    // consumption. Keep registered input-bound direct tools in that snapshot;
    // the request projection and dispatch still use the newly verified scope.
    const direct = [...registered].filter(name => !onDemandTools.has(name)
      && (activeTools.has(name) || inputBoundDirectTools.has(name)));
    return [...keepNonProduct, ...direct, ...(ownsSearch() ? [discoveryToolName] : [])];
  }
  function registry(context: typeof declarations, register: boolean, next: Map<string, any>) {
    return new Proxy(api, { get(target, property) {
      if (property === currentProductToolScope && discovery) return {registered, includes: (name: string) => activeTools.has(name)};
      // Rebinding replaces implementations, but keeps the original SDK handlers.
      if (!register && property === 'on') return () => {};
      if (property !== 'registerTool') {
        const value = Reflect.get(target, property);
        return typeof value === 'function' ? value.bind(target) : value;
      }
      return (tool: any) => {
        const {name} = tool;
        if (register) registered.add(name);
        if ((!allowed || allowed.has(name)) && (!discovery || hasRequiredToolBinding(name, context))) {
          next.set(name, tool);
        }
        if (!register || (allowed && !allowed.has(name))) return;
        const needsDiscovery = context.taskId ? taskToolNeedsDiscovery(name) : workspaceToolNeedsDiscovery(name);
        const onDemand = toolNames?.has(name) && !tool.exposure && needsDiscovery;
        if (onDemand) onDemandTools.add(name);
        else if (discovery && isInputBoundTool(name)) inputBoundDirectTools.add(name);
        target.registerTool({
          ...tool,
          ...(onDemand ? {exposure: discovery ? 'deferred' : 'codemode'} : {}),
          execute: (...args: any[]) => {
            const implementation = activeTools.get(name);
            if (!implementation) throw new Error('该操作不在当前已消费输入的能力范围。');
            return implementation.execute(...args);
          },
        });
      };
    }});
  }
  return {
    needsEditDirection, onDemandTools, initialActiveToolNames,
    async extension(agent: ToolRegistrar) {
      api = agent;
      await initialRuntime.register(registry(declarations, true, activeTools));
      if (discovery?.mode === 'tool_search' && onDemandTools.size > 0) {
        // The SDK owns ranking, schema compatibility checks and activation.
        // Only the current product tools are in this search surface.
        registerScopedToolSearch(agent as Parameters<typeof registerScopedToolSearch>[0], discovery.createToolSearchExtension,
          name => onDemandTools.has(name) && activeTools.has(name), name => loaded.add(name));
      }
    },
    async rebind(nextEnvironment: Record<string, string | undefined>) {
      const context = readAgentContext(nextEnvironment);
      const next = new Map<string, any>();
      await createDiaryTools(nextEnvironment, declarations, businessCall).register(registry(context, false, next));
      activeTools = next;
      loaded.clear();
    },
    projectToolDeclarations<T extends Parameters<typeof projectToolDeclarations>[0][number]>(messages: T[]) {
      if (!discovery) return messages;
      return projectToolDeclarations(messages, name => {
        if (name === discoveryToolName && ownsSearch()) return hasSearch();
        if (!registered.has(name)) return true;
        return activeTools.has(name) && (!onDemandTools.has(name) || loaded.has(name));
      });
    },
  };
}
export default function (agent: ToolRegistrar) { return createDiaryExtension(process.env).extension(agent); }
